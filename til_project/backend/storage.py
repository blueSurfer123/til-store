import os

from django.conf import settings
from django.core.files.storage import FileSystemStorage


class PrivateFileStorage(FileSystemStorage):
    """Stores files under PRIVATE_MEDIA_ROOT instead of MEDIA_ROOT.

    Nothing serves that folder (not Django's DEBUG media route, not nginx), so a
    game file can only be fetched through the owner-only library download.

    The location is read from settings on every access rather than cached, so
    tests can point it at a temporary folder with override_settings.
    """

    @property
    def base_location(self):
        return settings.PRIVATE_MEDIA_ROOT

    @property
    def location(self):
        return os.path.abspath(self.base_location)


private_storage = PrivateFileStorage()
