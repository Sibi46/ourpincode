from django.test import TestCase, Client, override_settings
from django.urls import reverse
from django.core.cache import cache
from django.contrib.auth.hashers import make_password
from unittest.mock import patch
import time
import uuid
from jobs.models import User, CompanyProfile, ShopProfile
from jobs.business_categories import business_category_names


@override_settings(ALLOWED_HOSTS=['testserver'], SECURE_SSL_REDIRECT=False,
                   PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class HuntOnboardingTests(TestCase):
    def setUp(self):
        cache.clear()
        self.url = reverse('treasure_hunt:account')
        self.shop_url = reverse('treasure_hunt:register_shop')

    def payload(self, intent='shop', **changes):
        data = {'intent': intent, 'mode': 'create', 'name': 'New Owner', 'phone': '9876543201',
                'password': 'LocalPass123', 'confirm_password': 'LocalPass123'}
        data.update(changes)
        return data

    def create(self, intent='shop', **changes):
        data = self.payload(intent, **changes)
        if data['mode'] == 'create' and 'otp' not in changes:
            token = uuid.uuid4().hex
            session = self.client.session; session['hunt_signup_challenge'] = token; session.save()
            cache.set('hunt-signup:' + token, {'phone': data['phone'], 'hash': make_password('123456'), 'expires': time.time() + 300}, 300)
            data['otp'] = '123456'
        return self.client.post(self.url, data, HTTP_X_REQUESTED_WITH='XMLHttpRequest')

    def test_anonymous_buttons_open_account_flow_and_shop_requires_login(self):
        response = self.client.get(reverse('treasure_hunt:index'))
        self.assertContains(response, '/treasure-hunt/account/?intent=shop')
        self.assertContains(response, '/treasure-hunt/account/?intent=participate')
        self.assertNotContains(response, 'data-account-popup')
        page = self.client.get(self.url + '?intent=shop')
        self.assertContains(page, 'reg-card hunt-legacy-account')
        self.assertContains(page, 'next=/treasure-hunt/shop-owner/register/')
        self.assertEqual(self.client.get(self.shop_url).status_code, 302)
        self.assertFalse(CompanyProfile.objects.exists())

    def test_create_account_then_shop_autofills_without_duplicate_account_or_password_change(self):
        response = self.create(admin_role='super_admin', user_type='shop')
        self.assertEqual(response.json()['url'], self.shop_url)
        user = User.objects.get(phone='9876543201')
        self.assertEqual(user.user_type, 'individual'); self.assertEqual(user.admin_role, '')
        self.assertFalse(CompanyProfile.objects.exists())
        response = self.client.get(self.shop_url)
        self.assertTemplateUsed(response, 'register.html')
        self.assertEqual(response.context['form']['owner_name'].value(), 'New Owner')
        self.assertEqual(response.context['form']['phone'].value(), user.phone)
        response = self.client.post(self.shop_url, {'owner_name': 'Forged Owner', 'phone': '9876543299',
            'org_name': 'My Ice Cream Shop', 'industry': business_category_names()[0],
            'address': 'One Main Road', 'area': 'Selaiyur', 'emp_pincode': '600073'})
        self.assertRedirects(response, reverse('treasure_hunt:owner_submit'))
        user.refresh_from_db()
        self.assertEqual(user.get_full_name(), 'New Owner'); self.assertEqual(user.phone, '9876543201')
        self.assertTrue(user.check_password('LocalPass123'))
        self.assertEqual(User.objects.count(), 1)
        self.assertEqual(CompanyProfile.objects.get(user=user).company_name, 'My Ice Cream Shop')
        self.assertEqual(ShopProfile.objects.get(user=user).owner_name, 'New Owner')
        self.assertRedirects(self.client.get(self.shop_url), reverse('treasure_hunt:owner_submit'))

    def test_participant_create_logs_in_without_creating_shop(self):
        response = self.create('participate')
        self.assertEqual(response.json()['url'], reverse('treasure_hunt:index'))
        self.assertIn('_auth_user_id', self.client.session)
        self.assertFalse(CompanyProfile.objects.exists())

    def test_validation_and_duplicate_phone_leave_existing_account_unchanged(self):
        for changes in [{'name': 'Owner123'}, {'phone': 'abc123'}, {'password': '123'},
                        {'confirm_password': 'WrongPassword'}, {'intent': 'https://example.com'}]:
            self.assertEqual(self.create(**changes).status_code, 400)
        self.assertFalse(User.objects.exists())
        existing = User.objects.create_user('existing', phone='9876543201', password='ExistingPass')
        self.assertEqual(self.create().status_code, 400)
        existing.refresh_from_db(); self.assertTrue(existing.check_password('ExistingPass'))
        self.assertEqual(User.objects.count(), 1)

    def test_sign_in_preserves_selected_flow_and_rejects_inactive_users(self):
        user = User.objects.create_user('old-owner', phone='9876543201', password='ExistingPass')
        response = self.create(mode='login', password='ExistingPass', name='', confirm_password='')
        self.assertEqual(response.json()['url'], self.shop_url)
        self.assertEqual(int(self.client.session['_auth_user_id']), user.pk)
        self.client.logout(); user.is_active = False; user.save(update_fields=['is_active'])
        self.assertEqual(self.create(mode='login', password='ExistingPass').status_code, 400)
        self.assertNotIn('_auth_user_id', self.client.session)

    def test_account_csrf_and_throttling(self):
        secure = Client(enforce_csrf_checks=True)
        self.assertEqual(secure.post(self.url, self.payload()).status_code, 403)
        for i in range(10):
            self.create(mode='login', password='WrongPassword')
        self.assertEqual(self.create().status_code, 429)
        self.assertFalse(User.objects.exists())

    def test_registered_business_skips_registration_and_invalid_pincode_cannot_save(self):
        self.create()
        response = self.client.post(self.shop_url, {'shop_name': 'Shop', 'category': business_category_names()[0],
            'address': 'One Main Road', 'area': 'Selaiyur', 'pincode': '600100'})
        self.assertEqual(response.status_code, 400)
        self.assertFalse(CompanyProfile.objects.exists())
        user = User.objects.get(); CompanyProfile.objects.create(user=user, company_name='Existing Shop')
        self.assertRedirects(self.client.get(self.shop_url), reverse('treasure_hunt:owner_submit'))


    def send_code(self, phone='9876543201', code='123456'):
        with override_settings(TWO_FACTOR_API_KEY='local-test-key'), patch('treasure_hunt.otp.generate_code', return_value=code), patch('treasure_hunt.otp.requests.get') as sms:
            sms.return_value.json.return_value = {'Status': 'Success'}
            return self.client.post(reverse('treasure_hunt:send_signup_otp'), {'phone': phone})

    def test_sms_otp_is_required_and_consumed_after_successful_registration(self):
        self.assertEqual(self.client.post(self.url, self.payload()).status_code, 400)
        self.assertFalse(User.objects.exists())
        response = self.send_code()
        self.assertTrue(response.json()['success'])
        self.assertNotContains(response, '123456')
        token = self.client.session['hunt_signup_challenge']
        self.assertNotIn('123456', str(cache.get('hunt-signup:' + token)))
        response = self.client.post(self.url, self.payload(otp='123456'))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(User.objects.count(), 1)
        self.assertIsNone(cache.get('hunt-signup:' + token))
        self.assertNotIn('hunt_signup_challenge', self.client.session)

    def test_otp_is_bound_to_phone_and_session_and_expires(self):
        self.send_code()
        self.assertEqual(self.client.post(self.url, self.payload(otp='123456', phone='9876543202')).status_code, 400)
        other = Client()
        self.assertEqual(other.post(self.url, self.payload(otp='123456')).status_code, 400)
        token = self.client.session['hunt_signup_challenge']
        challenge = cache.get('hunt-signup:' + token); challenge['expires'] = time.time() - 1
        cache.set('hunt-signup:' + token, challenge, 300)
        self.assertEqual(self.client.post(self.url, self.payload(otp='123456')).status_code, 400)
        self.assertFalse(User.objects.exists())

    def test_five_wrong_attempts_invalidate_otp_and_resend_invalidates_old_code(self):
        self.send_code()
        for _ in range(5):
            self.assertEqual(self.client.post(self.url, self.payload(otp='999999')).status_code, 400)
        self.assertEqual(self.client.post(self.url, self.payload(otp='123456')).status_code, 400)
        cache.delete('hunt-otp-cooldown:9876543201')
        self.assertTrue(self.send_code(code='654321').json()['success'])
        self.assertEqual(self.client.post(self.url, self.payload(otp='123456')).status_code, 400)
        self.assertEqual(self.client.post(self.url, self.payload(otp='654321')).status_code, 302)

    def test_sms_failure_missing_key_and_resend_cooldown(self):
        with override_settings(TWO_FACTOR_API_KEY=''):
            response = self.client.post(reverse('treasure_hunt:send_signup_otp'), {'phone': '9876543201'})
            self.assertEqual(response.status_code, 503)
            self.assertNotIn('hunt_signup_challenge', self.client.session)
        self.send_code()
        self.assertEqual(self.send_code().status_code, 429)
        secure = Client(enforce_csrf_checks=True)
        self.assertEqual(secure.post(reverse('treasure_hunt:send_signup_otp'), {'phone': '9876543201'}).status_code, 403)


    def test_old_sign_in_keeps_shop_signup_link_and_blocks_inactive_account(self):
        url = reverse('login') + '?next=' + self.shop_url
        response = self.client.get(url)
        self.assertTemplateUsed(response, 'login.html')
        self.assertContains(response, '/treasure-hunt/account/?intent=shop')
        user = User.objects.create_user('inactive-owner', phone='9876543201', password='ExistingPass', is_active=False)
        self.client.post(url, {'username': user.phone, 'password': 'ExistingPass'})
        self.assertNotIn('_auth_user_id', self.client.session)
