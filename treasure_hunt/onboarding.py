"""Account-first entry for shop owners and Treasure Hunt participants."""
from django import forms
from django.contrib.auth import login
from django.contrib.auth.backends import ModelBackend
from django.contrib.auth.decorators import login_required
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods
from jobs.models import User, CompanyProfile, ShopProfile
from jobs.person_names import valid_person_name
from jobs.business_categories import business_category_names


class AccountForm(forms.Form):
    intent = forms.ChoiceField(choices=[('shop', 'Shop'), ('participate', 'Participate')], widget=forms.HiddenInput)
    mode = forms.ChoiceField(choices=[('create', 'Create account'), ('login', 'Sign in')], initial='create', label='Account')
    name = forms.CharField(max_length=100, required=False, label='Full name', widget=forms.TextInput(attrs={'autocomplete': 'name'}))
    phone = forms.RegexField(r'^[6-9][0-9]{9}$', max_length=10, label='Phone number', widget=forms.TextInput(attrs={'type': 'tel', 'inputmode': 'numeric', 'autocomplete': 'tel', 'maxlength': 10}))
    password = forms.CharField(max_length=128, widget=forms.PasswordInput(attrs={'autocomplete': 'new-password'}))
    otp = forms.RegexField(r'^[0-9]{6}$', required=False, label='6-digit OTP', widget=forms.TextInput(attrs={'inputmode': 'numeric', 'autocomplete': 'one-time-code', 'maxlength': 6}))
    confirm_password = forms.CharField(max_length=128, required=False, label='Confirm password', widget=forms.PasswordInput(attrs={'autocomplete': 'new-password'}))

    def clean(self):
        data = super().clean()
        if data.get('mode') == 'create':
            if not valid_person_name(data.get('name', '')):
                self.add_error('name', 'Enter your name using letters and spaces only.')
            if len(data.get('password', '')) < 8:
                self.add_error('password', 'Use at least 8 characters.')
            if data.get('password') != data.get('confirm_password'):
                self.add_error('confirm_password', 'Passwords do not match.')
        return data


def destination(intent):
    if intent == 'shop':
        return reverse('treasure_hunt:register_shop')
    return reverse('treasure_hunt:play')


def account_destination(request, intent):
    from django.urls import resolve, Resolver404
    value = request.POST.get('return_to', '') if request.method == 'POST' else request.GET.get('return_to', '')
    if value.startswith('/relay-quiz/'):
        try:
            if resolve(value).view_name in {'relay_quiz:index', 'relay_quiz:detail', 'relay_quiz:invite'}:
                return value
        except Resolver404:
            pass
    return destination(intent)


@require_http_methods(['GET', 'POST'])
def account(request):
    intent = request.POST.get('intent') if request.method == 'POST' else request.GET.get('intent', 'participate')
    intent = intent if intent in {'shop', 'participate'} else 'participate'
    if request.user.is_authenticated:
        url = account_destination(request, intent)
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': True, 'url': url})
        return redirect(url)
    form = AccountForm(request.POST if request.method == 'POST' else None, initial={'intent': intent, 'mode': 'create'})
    status = 200
    if request.method == 'POST':
        from jobs.views import _rate_limit, _get_client_ip
        if not _rate_limit('hunt-account:' + _get_client_ip(request), 10, 300):
            form.add_error(None, 'Too many attempts. Please wait 5 minutes and try again.')
            status = 429
        elif form.is_valid():
            data = form.cleaned_data
            matches = User.objects.filter(Q(phone=data['phone']) | Q(business_phone=data['phone']) | Q(username=data['phone']))
            user = None
            if data['mode'] == 'login':
                candidate = matches.first()
                if candidate:
                    user = ModelBackend().authenticate(request, username=candidate.username, password=data['password'])
                if not user:
                    form.add_error(None, 'Phone number or password is incorrect.')
            elif matches.exists():
                form.add_error('phone', 'This phone number already has an account. Choose Sign in.')
            else:
                from .otp import verify_signup
                otp_error = verify_signup(request, data['phone'], data.get('otp', ''))
                if otp_error:
                    form.add_error('otp', otp_error)
                try:
                    with transaction.atomic():
                        if not form.errors:
                            user = User.objects.create_user(username=data['phone'], phone=data['phone'],
                                first_name=data['name'].strip(), password=data['password'], user_type='individual', pincode='600073')
                except IntegrityError:
                    form.add_error('phone', 'This phone number already has an account. Choose Sign in.')
            if user:
                if data['mode'] == 'create':
                    from .otp import consume_signup
                    consume_signup(request)
                login(request, user, backend='django.contrib.auth.backends.ModelBackend')
                url = account_destination(request, data['intent'])
                if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                    return JsonResponse({'success': True, 'url': url})
                return redirect(url)
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': False, 'errors': form.errors.get_json_data()}, status=status if status != 200 else 400)
        status = status if status != 200 else 400
    return render(request, 'treasure_hunt/account.html', {'account_form': form, 'legacy_account_ui': True,
        'account_next': account_destination(request, intent), 'account_return': account_destination(request, intent) if account_destination(request, intent).startswith('/relay-quiz/') else ''}, status=status)


class ShopForm(forms.Form):
    owner_name = forms.CharField(label='Owner / contact name', disabled=True, required=False)
    phone = forms.CharField(label='Account phone number', disabled=True, required=False)
    shop_name = forms.CharField(max_length=200, label='Shop name')
    category = forms.ChoiceField(label='Business category')
    address = forms.CharField(widget=forms.Textarea(attrs={'rows': 3}))
    area = forms.CharField(max_length=100, label='Area / locality', initial='Selaiyur')
    pincode = forms.ChoiceField(choices=[('600073', '600073')], initial='600073')
    logo = forms.ImageField(required=False, label='Shop logo (optional)')
    banner_image = forms.ImageField(required=False, label='Shop banner (optional)')

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        self.initial.update(owner_name=user.get_full_name(), phone=user.phone or user.business_phone)
        self.fields['category'].choices = [('', 'Select a category')] + [(name, name) for name in business_category_names()]


@login_required
@require_http_methods(['GET', 'POST'])
def register_shop(request):
    if CompanyProfile.objects.filter(user=request.user).exists():
        return redirect('treasure_hunt:owner_submit')
    data = request.POST.copy() if request.method == 'POST' else None
    if data is not None and 'org_name' in data:
        data['shop_name'] = data.get('org_name', '')
        data['category'] = data.get('industry', '')
        data['pincode'] = data.get('emp_pincode', '')
    form = ShopForm(data, request.FILES or None, user=request.user)
    if request.method == 'POST' and form.is_valid():
        with transaction.atomic():
            user = User.objects.select_for_update().get(pk=request.user.pk, is_active=True)
            if not CompanyProfile.objects.filter(user=user).exists():
                data = form.cleaned_data
                user.user_type = 'shop'
                user.pincode = data['pincode']
                user.address = data['address']
                user.city = data['area']
                user.save(update_fields=['user_type', 'pincode', 'address', 'city'])
                profile = CompanyProfile.objects.create(user=user, company_name=data['shop_name'], industry=data['category'], logo=data.get('logo'), banner_image=data.get('banner_image'))
                ShopProfile.objects.update_or_create(user=user, defaults={'shop_name': data['shop_name'],
                    'shop_type': data['category'], 'owner_name': user.get_full_name(), 'logo': profile.logo, 'banner_image': profile.banner_image})
        return redirect('treasure_hunt:owner_submit')
    return render(request, 'register.html', {'form': form, 'hunt_shop_registration': True,
        'business_categories': business_category_names()})
