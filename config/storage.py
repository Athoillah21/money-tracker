"""Static file storage.

WhiteNoise's manifest storage hashes filenames for cache-busting, which is what
you want in production. Its default behaviour on a name that is missing from the
manifest is to raise, which takes the whole page down -- and the manifest does
not exist at all until `collectstatic` has run. That turns "I forgot to run
collectstatic" and "I am running the tests" into a 500 on every view.

Falling back to the unhashed path instead means a missing entry costs you cache
busting for that one file, rather than the site.
"""

from whitenoise.storage import CompressedManifestStaticFilesStorage


class ForgivingManifestStaticFilesStorage(CompressedManifestStaticFilesStorage):
    manifest_strict = False
