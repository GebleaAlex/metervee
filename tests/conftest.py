"""Settings shared by every test file, whichever of them is run."""

from hypothesis import settings

settings.register_profile("metervee", deadline=None, max_examples=200)
settings.load_profile("metervee")
