from ..i18n import tr
from ..pinterest import pin_url, worker
from .video_download_page import VideoDownloadPage


class PinterestPage(VideoDownloadPage):
    def __init__(self, context):
        super().__init__(context, service="Pinterest", link_placeholder="https://www.pinterest.com/pin/…",
                         parse_url=pin_url, task_worker=worker,
                         subtitle=tr('Изображения, видео и аудио из общедоступных пинов.'),
                         link_label=tr('Ссылка на пин Pinterest'), lookup_label=tr('Загрузить пин'),
                         components_hint=tr('Для первой загрузки видео приложение скачает компоненты (около 166 МБ).'))
