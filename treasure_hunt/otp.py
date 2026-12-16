"""Short-lived, phone-bound signup verification for Treasure Hunt accounts."""
import secrets
import time
import requests
from django.conf import settings
from django.contrib.auth.hashers import make_password, check_password
from django.core.cache import cache
from django.db.models import Q
from django.http import JsonResponse
from django.views.decorators.http import require_POST
from jobs.models import User

TTL = 300
SESSION_KEY = 'hunt_signup_challenge'


def generate_code():
    return str(secrets.randbelow(900000) + 100000)


def verify_signup(request, phone, code):
    token = request.session.get(SESSION_KEY, '')
    key = 'hunt-signup:' + token
    challenge = cache.get(key) if token else None
    if not challenge or challenge['phone'] != phone or challenge['expires'] <= time.time():
        return 'OTP expired or phone number changed. Send a new OTP.'
    attempts_key = key + ':attempts'
    cache.add(attempts_key, 0, TTL)
    try:
        attempts = cache.incr(attempts_key)
    except ValueError:
        return 'OTP expired. Send a new OTP.'
    if attempts > 5:
        cache.delete(key)
        return 'Too many incorrect attempts. Send a new OTP.'
    if not check_password(code, challenge['hash']):
        if attempts >= 5:
            cache.delete(key)
        return 'Incorrect OTP. Please try again.'
    return ''


def consume_signup(request):
    token = request.session.pop(SESSION_KEY, '')
    if token:
        cache.delete_many(['hunt-signup:' + token, 'hunt-signup:' + token + ':attempts'])


@require_POST
def send_signup_otp(request):
    if request.user.is_authenticated:
        return JsonResponse({'success': False, 'error': 'You are already signed in.'}, status=400)
    phone = request.POST.get('phone', '').strip()
    if len(phone) != 10 or not phone.isascii() or not phone.isdigit() or phone[0] not in '6789':
        return JsonResponse({'success': False, 'error': 'Enter a valid 10-digit mobile number.'}, status=400)
    if User.objects.filter(Q(phone=phone) | Q(business_phone=phone) | Q(username=phone)).exists():
        return JsonResponse({'success': False, 'error': 'This phone is already registered. Choose Sign in.'}, status=400)
    if cache.get('hunt-otp-cooldown:' + phone):
        return JsonResponse({'success': False, 'error': 'Please wait 60 seconds before resending.'}, status=429)
    from jobs.views import _rate_limit, _get_client_ip
    if not _rate_limit('hunt-otp-send:' + phone, 3, 600) or not _rate_limit('hunt-otp-ip:' + _get_client_ip(request), 10, 600):
        return JsonResponse({'success': False, 'error': 'Too many OTP requests. Please try again in 10 minutes.'}, status=429)
    if not settings.TWO_FACTOR_API_KEY:
        return JsonResponse({'success': False, 'error': 'SMS verification is unavailable. Please try again later.'}, status=503)
    code = generate_code()
    url = f'https://2factor.in/API/V1/{settings.TWO_FACTOR_API_KEY}/SMS/{phone}/{code}/{settings.TWO_FACTOR_OTP_TEMPLATE}'
    try:
        result = requests.get(url, timeout=10).json()
        sent = result.get('Status') == 'Success'
    except (requests.RequestException, ValueError, AttributeError):
        sent = False
    if not sent:
        return JsonResponse({'success': False, 'error': 'Could not send SMS. Please try again later.'}, status=503)
    consume_signup(request)
    token = secrets.token_urlsafe(32)
    cache.set('hunt-signup:' + token, {'phone': phone, 'hash': make_password(code), 'expires': time.time() + TTL}, TTL)
    request.session[SESSION_KEY] = token
    cache.set('hunt-otp-cooldown:' + phone, True, 60)
    return JsonResponse({'success': True, 'message': 'OTP sent to your phone. It is valid for 5 minutes.'})
