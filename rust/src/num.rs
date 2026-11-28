//! Exact rational numbers that are fast when they are small.
//!
//! Almost every number the engine handles fits in a pair of 128-bit integers, and
//! arithmetic on those needs no allocation. `Num` keeps such numbers as `Small` and does
//! checked arithmetic on them. The moment an intermediate result would overflow, the
//! operation is redone with arbitrary-precision integers and the result becomes `Big`.
//! So the answer is always exact; only the speed depends on the size of the numbers.

use std::cmp::Ordering;
use std::ops::{Add, AddAssign, Div, Mul, Sub};

use num_bigint::BigInt;
use num_rational::BigRational;
use num_traits::{Signed, ToPrimitive, Zero};

/// An exact rational number.
#[derive(Clone, Debug)]
pub enum Num {
    /// Numerator and denominator, with the denominator positive and no common factor.
    Small(i128, i128),
    Big(BigRational),
}

/// Greatest common divisor. Zero only when both are zero.
///
/// 128-bit division is done in software and is slow, so numbers that fit in 64 bits (nearly
/// all of them) take the hardware path, and the rest use the binary algorithm, which only
/// shifts and subtracts.
fn gcd(a: i128, b: i128) -> i128 {
    let (mut a, mut b) = (a.unsigned_abs(), b.unsigned_abs());
    if let (Ok(mut x), Ok(mut y)) = (u64::try_from(a), u64::try_from(b)) {
        while y != 0 {
            (x, y) = (y, x % y);
        }
        return x as i128;
    }
    if a == 0 || b == 0 {
        return (a | b) as i128;
    }
    let shift = (a | b).trailing_zeros();
    a >>= a.trailing_zeros();
    loop {
        b >>= b.trailing_zeros();
        if a > b {
            (a, b) = (b, a);
        }
        b -= a;
        if b == 0 {
            // Only i128::MIN paired with itself or zero exceeds i128, and `small` refuses that.
            return (a << shift) as i128;
        }
    }
}

/// `numerator / denominator` in lowest terms, if that can be done without overflow.
fn small(numerator: i128, denominator: i128) -> Option<Num> {
    let divisor = gcd(numerator, denominator);
    // i128::MIN has no positive counterpart, so it cannot be normalised.
    if divisor == 0 || numerator == i128::MIN || denominator == i128::MIN {
        return None;
    }
    let sign = if denominator < 0 { -1 } else { 1 };
    Some(Num::Small(
        sign * (numerator / divisor),
        sign * (denominator / divisor),
    ))
}

impl Num {
    pub fn zero() -> Num {
        Num::Small(0, 1)
    }

    pub fn whole(value: i64) -> Num {
        Num::Small(value as i128, 1)
    }

    /// `numerator / denominator`. The denominator must not be zero.
    pub fn ratio(numerator: i64, denominator: i64) -> Num {
        small(numerator as i128, denominator as i128).expect("i64 values always fit")
    }

    /// `numerator / denominator`. The denominator must not be zero.
    pub fn from_i128(numerator: i128, denominator: i128) -> Num {
        small(numerator, denominator).unwrap_or_else(|| {
            Num::Big(BigRational::new(
                BigInt::from(numerator),
                BigInt::from(denominator),
            ))
        })
    }

    pub fn from_big(numerator: BigInt, denominator: BigInt) -> Num {
        match (numerator.to_i128(), denominator.to_i128()) {
            (Some(n), Some(d)) => {
                small(n, d).unwrap_or_else(|| Num::Big(BigRational::new(numerator, denominator)))
            }
            _ => Num::Big(BigRational::new(numerator, denominator)),
        }
    }

    pub fn to_big(&self) -> BigRational {
        match self {
            Num::Small(n, d) => BigRational::new_raw(BigInt::from(*n), BigInt::from(*d)),
            Num::Big(value) => value.clone(),
        }
    }

    /// Numerator and denominator in lowest terms.
    pub fn to_pair(&self) -> (BigInt, BigInt) {
        match self {
            Num::Small(n, d) => (BigInt::from(*n), BigInt::from(*d)),
            Num::Big(value) => (value.numer().clone(), value.denom().clone()),
        }
    }

    pub fn is_negative(&self) -> bool {
        match self {
            Num::Small(n, _) => *n < 0,
            Num::Big(value) => value.is_negative(),
        }
    }

    pub fn is_positive(&self) -> bool {
        match self {
            Num::Small(n, _) => *n > 0,
            Num::Big(value) => value.is_positive(),
        }
    }

    pub fn is_zero(&self) -> bool {
        match self {
            Num::Small(n, _) => *n == 0,
            Num::Big(value) => value.is_zero(),
        }
    }

    /// The largest whole number that is not above this one.
    pub fn floor(&self) -> Num {
        match self {
            Num::Small(n, d) => Num::Small(n.div_euclid(*d), 1),
            Num::Big(value) => demote(value.floor()),
        }
    }

    /// This number as an i64, if it is a whole number that fits.
    pub fn to_i64(&self) -> Option<i64> {
        match self {
            Num::Small(n, 1) => i64::try_from(*n).ok(),
            Num::Small(..) => None,
            Num::Big(value) => {
                if value.is_integer() {
                    value.numer().to_i64()
                } else {
                    None
                }
            }
        }
    }

    /// The nearest whole number, with halves going to the even one.
    pub fn round_half_even(&self) -> Num {
        let below = self.floor();
        let rest = self - &below;
        let half = Num::ratio(1, 2);
        match rest.cmp(&half) {
            Ordering::Less => below,
            Ordering::Greater => below + Num::whole(1),
            Ordering::Equal => {
                let even = (&below / &Num::whole(2)).floor() * Num::whole(2) == below;
                if even { below } else { below + Num::whole(1) }
            }
        }
    }

    fn add_ref(&self, other: &Num) -> Num {
        if let (Num::Small(a, b), Num::Small(c, d)) = (self, other) {
            let divisor = gcd(*b, *d);
            let fast = (|| {
                let left = a.checked_mul(d / divisor)?;
                let right = c.checked_mul(b / divisor)?;
                small(left.checked_add(right)?, b.checked_mul(d / divisor)?)
            })();
            if let Some(result) = fast {
                return result;
            }
        }
        demote(self.to_big() + other.to_big())
    }

    fn negated(&self) -> Num {
        match self {
            Num::Small(n, d) if *n != i128::MIN => Num::Small(-n, *d),
            _ => demote(-self.to_big()),
        }
    }

    fn mul_ref(&self, other: &Num) -> Num {
        if let (Num::Small(a, b), Num::Small(c, d)) = (self, other) {
            // Cancel across the two fractions first, so the products stay small.
            let (first, second) = (gcd(*a, *d).max(1), gcd(*c, *b).max(1));
            let fast = (|| {
                small(
                    (a / first).checked_mul(c / second)?,
                    (b / second).checked_mul(d / first)?,
                )
            })();
            if let Some(result) = fast {
                return result;
            }
        }
        demote(self.to_big() * other.to_big())
    }

    fn div_ref(&self, other: &Num) -> Num {
        assert!(!other.is_zero(), "division by zero");
        match other {
            Num::Small(c, d) => {
                self.mul_ref(&small(*d, *c).unwrap_or_else(|| demote(other.to_big().recip())))
            }
            Num::Big(value) => demote(self.to_big() / value),
        }
    }
}

/// Go back to the small form when a big result fits in it.
fn demote(value: BigRational) -> Num {
    match (value.numer().to_i128(), value.denom().to_i128()) {
        (Some(n), Some(d)) if n != i128::MIN && d != i128::MIN => Num::Small(n, d),
        _ => Num::Big(value),
    }
}

impl PartialEq for Num {
    fn eq(&self, other: &Num) -> bool {
        self.cmp(other) == Ordering::Equal
    }
}

impl Eq for Num {}

impl PartialOrd for Num {
    fn partial_cmp(&self, other: &Num) -> Option<Ordering> {
        Some(self.cmp(other))
    }
}

impl Ord for Num {
    fn cmp(&self, other: &Num) -> Ordering {
        if let (Num::Small(a, b), Num::Small(c, d)) = (self, other) {
            if b == d {
                return a.cmp(c);
            }
            if let (Some(left), Some(right)) = (a.checked_mul(*d), c.checked_mul(*b)) {
                return left.cmp(&right);
            }
        }
        self.to_big().cmp(&other.to_big())
    }
}

macro_rules! operator {
    ($trait:ident, $method:ident, $implementation:expr) => {
        impl $trait<&Num> for &Num {
            type Output = Num;
            fn $method(self, other: &Num) -> Num {
                $implementation(self, other)
            }
        }
        impl $trait<Num> for &Num {
            type Output = Num;
            fn $method(self, other: Num) -> Num {
                $implementation(self, &other)
            }
        }
        impl $trait<&Num> for Num {
            type Output = Num;
            fn $method(self, other: &Num) -> Num {
                $implementation(&self, other)
            }
        }
        impl $trait<Num> for Num {
            type Output = Num;
            fn $method(self, other: Num) -> Num {
                $implementation(&self, &other)
            }
        }
    };
}

operator!(Add, add, Num::add_ref);
operator!(Sub, sub, |left: &Num, right: &Num| left
    .add_ref(&right.negated()));
operator!(Mul, mul, Num::mul_ref);
operator!(Div, div, Num::div_ref);

impl AddAssign<&Num> for Num {
    fn add_assign(&mut self, other: &Num) {
        *self = self.add_ref(other);
    }
}

impl AddAssign<Num> for Num {
    fn add_assign(&mut self, other: Num) {
        *self = self.add_ref(&other);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn big(numerator: i128, denominator: i128) -> BigRational {
        BigRational::new(BigInt::from(numerator), BigInt::from(denominator))
    }

    #[test]
    fn small_numbers_stay_small_and_in_lowest_terms() {
        let sum = Num::ratio(1, 6) + Num::ratio(1, 3);
        assert!(matches!(sum, Num::Small(1, 2)));
        assert!(matches!(Num::ratio(3, -6), Num::Small(-1, 2)));
        assert!(matches!(
            Num::ratio(10, 4) * Num::ratio(2, 5),
            Num::Small(1, 1)
        ));
        assert!(matches!(
            Num::ratio(7, 2) / Num::ratio(-7, 4),
            Num::Small(-2, 1)
        ));
        assert!(matches!(
            Num::ratio(1, 3) - Num::ratio(1, 3),
            Num::Small(0, 1)
        ));
    }

    #[test]
    fn an_overflow_is_redone_exactly_instead_of_wrapping() {
        let huge = Num::Small(i128::MAX / 2 + 7, 1);
        let product = &huge * &huge;
        assert!(matches!(product, Num::Big(_)));
        assert_eq!(product.to_big(), huge.to_big() * huge.to_big());
        // ... and a later result that fits again goes back to the small form.
        assert!(matches!(&product / &huge, Num::Small(..)));
        assert_eq!(&product / &huge, huge);

        let fine = Num::Small(1, i128::MAX - 1) + Num::Small(1, i128::MAX - 2);
        assert_eq!(fine.to_big(), big(1, i128::MAX - 1) + big(1, i128::MAX - 2));
    }

    #[test]
    fn the_two_gcd_paths_agree() {
        let wide = 1i128 << 70;
        for (a, b, expected) in [
            (0, 0, 0),
            (0, 7, 7),
            (-12, 18, 6),
            (wide * 6, wide * 9, wide * 3),
            (wide * 6, 9, 3),
            (wide + 1, wide, 1),
            (i128::MAX, i128::MAX, i128::MAX),
        ] {
            assert_eq!(gcd(a, b), expected, "gcd({a}, {b})");
            assert_eq!(gcd(b, a), expected, "gcd({b}, {a})");
        }
    }

    #[test]
    fn comparison_does_not_depend_on_the_form() {
        let small = Num::ratio(1, 2);
        let as_big = Num::Big(big(1, 2));
        assert_eq!(small, as_big);
        assert!(Num::ratio(1, 3) < as_big);
        assert!(Num::Small(i128::MAX, 3) > Num::Small(i128::MAX - 1, 3));
        assert!(Num::Small(i128::MAX, 2) > Num::Small(i128::MAX, 3));
    }

    #[test]
    fn floor_and_rounding_follow_the_python_reference() {
        assert_eq!(Num::ratio(-7, 2).floor(), Num::whole(-4));
        assert_eq!(Num::ratio(7, 2).floor(), Num::whole(3));
        for (numerator, expected) in [(1, 0), (3, 2), (5, 2), (7, 4), (-1, 0), (-3, -2), (4, 2)] {
            assert_eq!(
                Num::ratio(numerator, 2).round_half_even(),
                Num::whole(expected),
                "{numerator}/2"
            );
        }
        assert_eq!(Num::ratio(26, 10).round_half_even(), Num::whole(3));
    }
}
