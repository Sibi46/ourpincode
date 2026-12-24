"""Traffic reports and a signed, CSRF-protected engagement beacon."""
import csv
from datetime import datetime, time, timedelta
from django import forms
from django.conf import settings
from django.core import signing
from django.core.exceptions import ValidationError
from django.db.models import Count, Sum, Value, IntegerField, F, DateField
from django.db.models.functions import Coalesce, Greatest, Cast
from django.http import HttpResponse, HttpResponseBadRequest
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST
from treasure_hunt.views import manager_only
from .models import Visitor, Visit, PageView
from .middleware import SALT, YEAR, VISITOR_COOKIE, cookie_id, opted_out, set_cookies


@require_POST
def engagement(request):
    if not settings.SITE_ANALYTICS_ENABLED or opted_out(request):
        return HttpResponse(status=204)
    try:
        data = signing.loads(request.POST.get('token', ''), salt=SALT, max_age=86400)
        seconds = int(request.POST.get('seconds', ''))
        if seconds < 0:
            raise ValueError
        page = PageView.objects.select_related('visit').get(pk=data['page'],
            visit__visitor_id=cookie_id(request, VISITOR_COOKIE, YEAR))
    except (signing.BadSignature, KeyError, ValueError, TypeError, ValidationError, PageView.DoesNotExist):
        return HttpResponseBadRequest('Invalid traffic event.')
    now = timezone.now()
    # Never accept time beyond the page's age or reactivate an abandoned visit.
    if page.visit.last_seen < now-timedelta(minutes=30):
        return HttpResponse(status=204)
    seconds = min(seconds, max(0, int((now-page.created_at).total_seconds())), 7200)
    if seconds > page.active_seconds:
        PageView.objects.filter(pk=page.pk).update(active_seconds=Greatest('active_seconds', Value(seconds)))
        Visit.objects.filter(pk=page.visit_id).update(last_seen=now)
        Visitor.objects.filter(pk=page.visit.visitor_id).update(last_seen=now)
    response = HttpResponse(status=204)
    if seconds > page.active_seconds:
        set_cookies(response, request, page.visit.visitor_id, page.visit_id)
    response['Cache-Control'] = 'no-store'
    return response


class DateRange(forms.Form):
    start = forms.DateField(widget=forms.DateInput(attrs={'type':'date'}))
    end = forms.DateField(widget=forms.DateInput(attrs={'type':'date'}))

    def clean(self):
        data = super().clean()
        if data.get('start') and data.get('end'):
            if data['start'] > data['end']:
                raise forms.ValidationError('Start date must be before the end date.')
            if (data['end']-data['start']).days > 365:
                raise forms.ValidationError('Choose a date range of 366 days or less.')
            if data['end'] > timezone.localdate():
                raise forms.ValidationError('End date cannot be in the future.')
        return data


@manager_only
@require_GET
def dashboard(request):
    today = timezone.localdate()
    form = DateRange(request.GET if request.GET else {'start':today-timedelta(days=6), 'end':today})
    if not form.is_valid():
        return render(request, 'site_analytics/dashboard.html', {'range_form':form}, status=400)
    start, end = form.cleaned_data['start'], form.cleaned_data['end']
    since = timezone.make_aware(datetime.combine(start, time.min))
    until = timezone.make_aware(datetime.combine(end+timedelta(days=1), time.min))
    now = timezone.now()
    visits = Visit.objects.filter(started_at__gte=since, started_at__lt=until).annotate(
        page_count=Count('pages'), active=Coalesce(Sum('pages__active_seconds'), Value(0), output_field=IntegerField()))
    pages = PageView.objects.filter(created_at__gte=since, created_at__lt=until)
    settled = visits.filter(last_seen__lte=now-timedelta(minutes=30))
    settled_count = settled.count()
    bounces = settled.filter(page_count=1, active__lt=10).count()
    totals = visits.aggregate(count=Count('pk'), visitors=Count('visitor_id', distinct=True))
    active = pages.aggregate(seconds=Sum('active_seconds'))['seconds'] or 0
    session_seconds = visits.aggregate(seconds=Sum('active'))['seconds'] or 0
    avg = round(session_seconds / (totals['count'] or 1))
    # India is UTC+05:30; arithmetic avoids requiring MySQL timezone lookup tables.
    daily_visits = {row['day']:row for row in visits.annotate(day=Cast(F('started_at') + timedelta(minutes=330), output_field=DateField())).values('day').annotate(
        visits=Count('pk', distinct=True), visitors=Count('visitor_id', distinct=True))}
    daily_pages = {row['day']:row for row in pages.annotate(day=Cast(F('created_at') + timedelta(minutes=330), output_field=DateField())).values('day').annotate(
        views=Count('pk'), active=Sum('active_seconds'))}
    daily = []
    day = start
    while day <= end:
        v, p = daily_visits.get(day, {}), daily_pages.get(day, {})
        daily.append({'day':day,'visits':v.get('visits',0),'visitors':v.get('visitors',0),
            'views':p.get('views',0),'minutes':round((p.get('active') or 0)/60,1)})
        day += timedelta(days=1)
    if request.GET.get('download') == 'csv':
        response = HttpResponse(content_type='text/csv')
        response['Content-Disposition'] = f'attachment; filename="site-traffic-{start}-{end}.csv"'
        writer = csv.writer(response); writer.writerow(['Date (India)','Visitors','Visits','Page views','Active minutes'])
        for row in daily:
            writer.writerow([row['day'],row['visitors'],row['visits'],row['views'],row['minutes']])
        return response
    peak = max([r['visits'] for r in daily] or [1]) or 1
    for row in daily:
        row['bar'] = round(100*row['visits']/peak)
    grouped = lambda field: Visit.objects.filter(started_at__gte=since, started_at__lt=until).values(field).annotate(count=Count('pk')).order_by('-count', field)[:12]
    context = {'range_form':form, 'start':start, 'end':end, 'daily':daily, 'totals':totals,
        'page_views':pages.count(), 'returning':visits.filter(returning=True).values('visitor_id').distinct().count(),
        'new_visitors':Visitor.objects.filter(first_seen__gte=since, first_seen__lt=until).count(),
        'online':Visit.objects.filter(last_seen__gte=now-timedelta(minutes=5)).values('visitor_id').distinct().count(),
        'bounces':bounces, 'settled':settled_count, 'single_page':settled.filter(page_count=1).count(),
        'bounce_rate':round(100*bounces/settled_count,1) if settled_count else 0,
        'avg_minutes':avg//60, 'avg_seconds':avg%60, 'active_minutes':round(active/60,1),
        'top_pages':pages.values('path').annotate(views=Count('pk'), seconds=Sum('active_seconds')).order_by('-views','path')[:20],
        'devices':grouped('device'), 'browsers':grouped('browser'), 'sources':grouped('source'),
        'entry_pages':grouped('entry_path'), 'last_pages':grouped('last_path'),
        'tracking_since':Visitor.objects.order_by('first_seen').values_list('first_seen',flat=True).first(),
        'tracking_enabled':settings.SITE_ANALYTICS_ENABLED}
    return render(request, 'site_analytics/dashboard.html', context)
