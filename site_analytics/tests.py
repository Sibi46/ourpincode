import html
import re
from datetime import datetime, time, timedelta
from types import SimpleNamespace
from unittest.mock import patch
from django.core import signing
from django.core.cache import cache
from django.db import OperationalError
from django.test import Client, RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from jobs.models import User
from .models import Visitor, Visit, PageView
from .middleware import VISITOR_COOKIE, VISIT_COOKIE, SALT, route_path

UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/130.0 Safari/537.36'


@override_settings(SITE_ANALYTICS_ENABLED=True, SECURE_SSL_REDIRECT=False)
class TrafficTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = Client(HTTP_USER_AGENT=UA)

    def page(self, client=None):
        return (client or self.client).get('/treasure-hunt/')

    def token(self, response):
        return html.unescape(re.search(r'data-traffic-token="([^"]+)"', response.content.decode()).group(1))

    def test_pages_share_browser_and_session_and_do_not_store_private_query_values(self):
        first = self.client.get('/treasure-hunt/?email=private@example.com', HTTP_REFERER='https://www.google.com/search?q=secret')
        self.assertContains(first, 'site-traffic.js')
        self.assertIn(VISITOR_COOKIE, first.cookies)
        self.assertTrue(first.cookies[VISITOR_COOKIE]['httponly'])
        self.client.get('/explore/?feature=shops')
        self.assertEqual(Visitor.objects.count(), 1)
        self.assertEqual(Visit.objects.count(), 1)
        self.assertEqual(PageView.objects.count(), 2)
        visit = Visit.objects.get()
        self.assertEqual(visit.source, 'www.google.com')
        self.assertEqual(visit.device, 'Desktop'); self.assertEqual(visit.browser, 'Chrome')
        self.assertEqual(visit.last_path, '/explore/')
        self.assertNotIn('private', str(list(PageView.objects.values())))
        self.assertNotIn('secret', str(list(Visit.objects.values())))
        request = RequestFactory().get('/business/private-name/?phone=secret')
        request.resolver_match = SimpleNamespace(route='business/<str:company_id>/')
        self.assertEqual(route_path(request), '/business/:company_id/')

    def test_inactive_session_becomes_a_returning_visit_and_tampered_cookie_is_ignored(self):
        self.page()
        visit = Visit.objects.get(); Visit.objects.filter(pk=visit.pk).update(last_seen=timezone.now()-timedelta(minutes=31))
        self.page()
        self.assertEqual(Visitor.objects.count(), 1)
        self.assertEqual(Visit.objects.count(), 2)
        self.assertEqual(Visit.objects.filter(returning=True).count(), 1)
        self.client.cookies[VISITOR_COOKIE] = 'forged'
        self.page()
        self.assertEqual(Visitor.objects.count(), 2)

    def test_bots_admins_opt_out_redirects_and_private_pages_are_not_tracked(self):
        for header in [{'HTTP_USER_AGENT':'Googlebot'}, {'HTTP_DNT':'1'}, {'HTTP_SEC_GPC':'1'}]:
            client = Client(**header); response = self.page(client)
            self.assertNotIn(VISITOR_COOKIE, response.cookies)
        self.client.get('/')  # Redirects do not count twice.
        self.client.get('/missing-page/')
        self.client.get('/profile/')
        self.client.get('/static/no-file.js')
        admin = User.objects.create_user('traffic-admin', admin_role='super_admin')
        self.client.force_login(admin); self.page()
        self.assertEqual(Visitor.objects.count(), 0)
        self.assertEqual(PageView.objects.count(), 0)

    def test_tracking_failure_never_breaks_site(self):
        with patch('site_analytics.middleware.Visitor.objects.create', side_effect=OperationalError('database unavailable')):
            response = self.page()
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'data-traffic-token')

    def test_engagement_requires_signed_owned_token_and_csrf_and_time_cannot_decrease(self):
        secure = Client(enforce_csrf_checks=True, HTTP_USER_AGENT=UA)
        response = self.page(secure)
        token = self.token(response)
        page = PageView.objects.get()
        PageView.objects.filter(pk=page.pk).update(created_at=timezone.now()-timedelta(seconds=20))
        url = reverse('site_engagement')
        self.assertEqual(secure.post(url, {'token':token,'seconds':1000}).status_code, 403)
        data = {'token':token,'seconds':1000,'csrfmiddlewaretoken':secure.cookies['csrftoken'].value}
        self.assertEqual(secure.post(url, data).status_code, 204)
        page.refresh_from_db(); self.assertGreaterEqual(page.active_seconds, 20); self.assertLessEqual(page.active_seconds, 21)
        data['seconds'] = 2; secure.post(url, data)
        page.refresh_from_db(); self.assertGreaterEqual(page.active_seconds, 20)
        other = Client(HTTP_USER_AGENT=UA)
        self.assertEqual(other.post(url, {'token':token,'seconds':20}).status_code, 400)
        self.assertEqual(self.client.post(url, {'token':'bad','seconds':20}).status_code, 400)
        self.assertEqual(self.client.post(url, {'token':signing.dumps({'page':'bad-uuid'},salt=SALT),'seconds':20}).status_code, 400)

    def test_beacon_does_not_reopen_expired_visit(self):
        response = self.page(); page = PageView.objects.get()
        Visit.objects.filter(pk=page.visit_id).update(last_seen=timezone.now()-timedelta(minutes=31))
        response = self.client.post(reverse('site_engagement'), {'token':self.token(response),'seconds':60})
        self.assertEqual(response.status_code, 204)
        page.refresh_from_db(); self.assertEqual(page.active_seconds, 0)


@override_settings(SITE_ANALYTICS_ENABLED=False, SECURE_SSL_REDIRECT=False)
class ReportTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user('report-admin', admin_role='super_admin')
        self.staff = User.objects.create_user('report-staff', is_staff=True)
        self.client.force_login(self.admin)
        self.day = timezone.localdate()-timedelta(days=2)
        start = timezone.make_aware(datetime.combine(self.day, time(12)))
        a = Visitor.objects.create(first_seen=start, last_seen=start)
        b = Visitor.objects.create(first_seen=start, last_seen=start)
        for visitor, returning, seconds, pages in [(a,False,5,1),(a,True,30,2),(b,False,30,1)]:
            v = Visit.objects.create(visitor=visitor, started_at=start, last_seen=start+timedelta(seconds=seconds), returning=returning,
                device='Mobile',browser='Chrome',source='Direct',entry_path='/treasure-hunt/',last_path='/explore/')
            for i in range(pages):
                PageView.objects.create(visit=v, path='/treasure-hunt/' if i==0 else '/explore/',created_at=start,active_seconds=seconds//pages)
        self.url = reverse('site_analytics')
        self.params = {'start':str(self.day),'end':str(self.day)}

    def test_counts_quick_exits_returning_visitors_and_daily_totals(self):
        response = self.client.get(self.url, self.params)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['totals'], {'count':3,'visitors':2})
        self.assertEqual(response.context['page_views'], 4)
        self.assertEqual(response.context['bounces'], 1)
        self.assertEqual(response.context['single_page'], 2)
        self.assertEqual(response.context['bounce_rate'], 33.3)
        self.assertEqual(response.context['returning'], 1)
        self.assertEqual(response.context['daily'][0]['visits'], 3)
        self.assertEqual(response.context['daily'][0]['views'], 4)
        self.assertEqual(response.context['daily'][0]['visitors'], 2)
        self.assertContains(response, 'Most viewed pages')

    def test_auth_csv_invalid_ranges_and_empty_range(self):
        self.client.logout(); self.assertEqual(self.client.get(self.url).status_code, 302)
        self.client.force_login(self.staff); self.assertEqual(self.client.get(self.url).status_code, 403)
        self.client.force_login(self.admin)
        response = self.client.get(self.url, {**self.params,'download':'csv'})
        self.assertEqual(response['Content-Type'], 'text/csv')
        self.assertContains(response, str(self.day)+',2,3,4,')
        self.assertEqual(self.client.get(self.url, {'start':'bad','end':str(self.day)}).status_code, 400)
        self.assertEqual(self.client.get(self.url, {'start':str(self.day+timedelta(days=1)),'end':str(self.day)}).status_code, 400)
        response = self.client.get(self.url, {'start':str(self.day-timedelta(days=1)),'end':str(self.day-timedelta(days=1))})
        self.assertEqual(response.context['totals']['count'], 0)
        self.assertEqual(response.context['bounce_rate'], 0)

    def test_india_midnight_boundary_and_active_visits_are_not_bounces(self):
        start = timezone.make_aware(datetime.combine(self.day+timedelta(days=1), time(0,15)))
        a = Visitor.objects.create(first_seen=start,last_seen=start)
        v = Visit.objects.create(visitor=a,started_at=start,last_seen=timezone.now(),device='Desktop',browser='Safari',source='Direct',entry_path='/',last_path='/')
        PageView.objects.create(visit=v,path='/',created_at=start)
        response = self.client.get(self.url, {'start':str(self.day+timedelta(days=1)),'end':str(self.day+timedelta(days=1))})
        self.assertEqual(response.context['daily'][0]['visits'],1)
        self.assertEqual(response.context['settled'],0)
        self.assertEqual(response.context['bounces'],0)
