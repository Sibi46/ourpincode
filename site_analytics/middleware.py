"""First-party aggregate traffic tracking. No IPs, form values or raw user agents."""
import logging
import re
from datetime import timedelta
from urllib.parse import urlsplit
from uuid import UUID
from django.conf import settings
from django.core import signing
from django.core.cache import cache
from django.db import transaction
from django.middleware.csrf import get_token
from django.utils import timezone
from django.utils.cache import patch_vary_headers
from django.utils.html import format_html
from .models import Visitor, Visit, PageView

VISITOR_COOKIE = 'opc_visitor'
VISIT_COOKIE = 'opc_visit'
SALT = 'site-traffic-v1'
YEAR = 365 * 86400
EXCLUDE = ('/static/', '/media/', '/api/', '/site-analytics/', '/super-admin/', '/admin', '/dashboard/',
           '/employer/', '/jobseeker/', '/profile/', '/wallet/', '/billing/', '/messages/', '/notifications/',
           '/treasure-hunt/manage/', '/quiz/promotion-admin/', '/coupons/admin/')
BOT = re.compile(r'bot|crawler|spider|headless|uptime|healthcheck|curl|wget|python-requests|python-urllib', re.I)


def opted_out(request):
    return request.headers.get('DNT') == '1' or request.headers.get('Sec-GPC') == '1'


def cookie_id(request, name, age):
    value = request.get_signed_cookie(name, default='', salt=SALT, max_age=age)
    try:
        return UUID(value)
    except (ValueError, TypeError, AttributeError):
        return None


def set_cookies(response, request, visitor, visit):
    for name, value, age in [(VISITOR_COOKIE, visitor, YEAR), (VISIT_COOKIE, visit, 1800)]:
        response.set_signed_cookie(name, str(value), salt=SALT, max_age=age,
            secure=request.is_secure(), httponly=True, samesite='Lax')
    patch_vary_headers(response, ['Cookie'])


def browser_device(agent):
    device = 'Tablet' if re.search(r'ipad|tablet', agent, re.I) else 'Mobile' if re.search(r'mobile|iphone|android', agent, re.I) else 'Desktop'
    browser = next((name for pattern, name in [('Edg/','Edge'),('Firefox/','Firefox'),('Chrome/','Chrome'),('CriOS/','Chrome'),('Safari/','Safari')] if pattern.lower() in agent.lower()), 'Other')
    return browser, device


def route_path(request):
    match = getattr(request, 'resolver_match', None)
    route = getattr(match, 'route', '')
    if not route:
        return '/other/'
    return ('/' + re.sub(r'<(?:[^:>]+:)?([^>]+)>', r':\1', route).lstrip('/'))[:240]


def source_host(request):
    try:
        host = (urlsplit(request.headers.get('Referer', '')).hostname or '').lower()
        if not host or host in {'ourpincode.com', 'www.ourpincode.com', request.get_host().split(':')[0]}:
            return 'Direct'
        return host if re.fullmatch(r'[a-z0-9.-]{1,253}', host) else 'Other'
    except ValueError:
        return 'Other'


class TrafficMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        user = getattr(request, 'user', None)
        if (not getattr(settings, 'SITE_ANALYTICS_ENABLED', True) or request.method != 'GET'
            or response.status_code != 200 or response.streaming
            or not response.get('Content-Type', '').startswith('text/html')
            or request.path.startswith(EXCLUDE) or opted_out(request)
            or BOT.search(request.headers.get('User-Agent', ''))
            or (user and user.is_authenticated and (user.is_superuser or user.is_staff or user.admin_role))):
            return response
        # Insert only into complete HTML pages; partial/AJAX responses are not page views.
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return response
        content = response.content.decode(response.charset)
        if '</body>' not in content.lower():
            return response
        try:
            with transaction.atomic():
                now = timezone.now()
                visitor_id = cookie_id(request, VISITOR_COOKIE, YEAR)
                visitor = Visitor.objects.filter(pk=visitor_id).first() if visitor_id else None
                if not visitor:
                    visitor = Visitor.objects.create(first_seen=now, last_seen=now)
                visit_id = cookie_id(request, VISIT_COOKIE, 1800)
                visit = Visit.objects.filter(pk=visit_id, visitor=visitor, last_seen__gt=now-timedelta(minutes=30)).first() if visit_id else None
                path = route_path(request)
                if not visit:
                    browser, device = browser_device(request.headers.get('User-Agent', ''))
                    visit = Visit.objects.create(visitor=visitor, started_at=now, last_seen=now,
                        returning=visitor.visits.exists(), device=device, browser=browser,
                        source=source_host(request), entry_path=path, last_path=path)
                else:
                    Visit.objects.filter(pk=visit.pk).update(last_seen=now, last_path=path)
                Visitor.objects.filter(pk=visitor.pk).update(last_seen=now)
                page = PageView.objects.create(visit=visit, path=path, created_at=now)
            token = signing.dumps({'page': str(page.pk)}, salt=SALT)
            snippet = format_html('<script src="/static/js/site-traffic.js?v=1" data-traffic-token="{}" data-traffic-csrf="{}" defer></script>', token, get_token(request))
            at = content.lower().rfind('</body>')
            response.content = content[:at] + str(snippet) + content[at:]
            if response.has_header('Content-Length'):
                response['Content-Length'] = len(response.content)
            set_cookies(response, request, visitor.pk, visit.pk)
        except Exception:
            # Tracking must never prevent a page from loading (including during migrations).
            try:
                if cache.add('traffic-error-log', True, 60):
                    logging.getLogger(__name__).warning('Site traffic tracking unavailable; page served normally.')
            except Exception:
                pass
        return response
