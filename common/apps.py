from django.apps import AppConfig


class CommonConfig(AppConfig):
    name = 'common'

    def ready(self):
        from common.signals import connect_file_cleanup

        connect_file_cleanup()
