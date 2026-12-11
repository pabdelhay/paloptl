import logging

from django.contrib import admin
from django.http import HttpResponseServerError
from django.template import loader
from django.utils.translation import get_language

logger = logging.getLogger(__name__)


def server_error(request):
    """
    Render templates/500.html with the admin base header.

    Django's built-in handler renders 500.html with an empty context, which
    drops site_header and the rest of the admin chrome. This passes the same
    header context the admin uses, without building the app list.
    """
    try:
        template = loader.get_template('500.html')
        return HttpResponseServerError(template.render(_header_context(request), request))
    except Exception:
        logger.exception('Could not render 500.html')
        return HttpResponseServerError(_fallback_page(), content_type='text/html')


def _header_context(request):
    try:
        has_permission = admin.site.has_permission(request)
    except Exception:
        has_permission = False
    script_name = request.META.get('SCRIPT_NAME', '')
    site_url = script_name if admin.site.site_url == '/' and script_name else admin.site.site_url
    return {
        'site_title': admin.site.site_title,
        'site_header': admin.site.site_header,
        'site_url': site_url,
        'has_permission': has_permission,
        'available_apps': [],
        'is_popup': False,
        'is_nav_sidebar_enabled': False,
    }


def _fallback_page():
    if (get_language() or '').startswith('en'):
        title = 'Error 500'
        message = 'An unexpected problem stopped this page from loading. Please try again in a few minutes.'
    else:
        title = 'Erro 500'
        message = 'Um problema inesperado impediu o carregamento desta página. Tente novamente dentro de alguns minutos.'
    return (
        '<!DOCTYPE html><html><head><meta charset="utf-8"><title>{title}</title></head>'
        '<body><h1>{title}</h1><p>{message}</p></body></html>'
    ).format(title=title, message=message)
