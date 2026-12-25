from secrets import choice as choose_question
import io
from functools import wraps
from urllib.parse import urlsplit
from uuid import UUID
from datetime import timedelta

import qrcode
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Count, Q, Sum, Value, IntegerField
from django.db.models.functions import Coalesce
from django.http import FileResponse, HttpResponse, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_POST, require_safe

from .forms import HuntForm, StopForm, QuestionSet, AnswersForm, SelfieForm, PinLookupForm
from .models import Hunt, Stop, Question, Participation, Visit, PointEvent
from .services import award_points, deduct_wrong_answer, finish_shop, points_summary, scoreboard, open_hunts, next_stop, clue_text
from .flicks import upload_url


def is_manager(user):
    return user.is_authenticated and user.is_active and (user.is_superuser or user.admin_role == 'super_admin')


def manager_only(view):
    @login_required
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        if not is_manager(request.user):
            raise PermissionDenied
        return view(request, *args, **kwargs)
    return wrapped


def current_stop(entry):
    return next_stop(entry)


def allowed_hunt(hunt):
    if not hunt.is_open:
        raise PermissionDenied('This hunt is paused, not yet started, deleted or closed. Hunts close 60 days after starting; saved points remain available.')


def editable(hunt):
    return not hunt.active and not hunt.deleted_at and not hunt.is_closed and not hunt.participations.exists()


@require_safe
def index(request):
    from jobportal.seo import public_offers
    points = (PointEvent.objects.filter(visit__participation__user=request.user).aggregate(total=Sum('amount'))['total'] or 0) if request.user.is_authenticated else 0
    from relay_quiz.services import user_score
    relay_score = user_score(request.user)
    return render(request, 'treasure_hunt/index.html', {
        'landing_points': points, 'landing_relay_points': relay_score['total'],
        'landing_offers': list(public_offers().select_related('owner')[:3]),
    })


@login_required
@require_safe
def my_points(request):
    entries = list(Participation.objects.filter(user=request.user).select_related('hunt').annotate(
        earned=Coalesce(Sum('visits__point_events__amount'), Value(0), output_field=IntegerField()),
        pending_count=Count('visits', filter=Q(visits__selfie_status='pending') | Q(visits__flick__moderation_status='pending'), distinct=True),
    ).order_by('-started_at', '-pk'))
    for entry in entries:
        entry.pending_points = entry.pending_count * 10
    from relay_quiz.services import user_score
    relay_score = user_score(request.user)
    return render(request, 'treasure_hunt/points.html', {
        'relay_score': relay_score,
        'entries': entries, 'total_points': sum(entry.earned for entry in entries),
        'pending_points': sum(entry.pending_points for entry in entries),
    })


@login_required
@require_safe
def action(request, activity):
    if activity not in {'scan', 'questions', 'selfie'}:
        return HttpResponseBadRequest('Unknown hunt activity.')
    entries = Participation.objects.filter(user=request.user, hunt__in=open_hunts(), completed_at__isnull=True).select_related('hunt').order_by('-started_at', '-pk')
    if entries.count() == 1:
        entry = entries.first()
        stop = current_stop(entry)
        visit = entry.visits.filter(stop=stop).first() if stop else None
        if not stop:
            return redirect('treasure_hunt:progress', pk=entry.hunt_id)
        if activity != 'scan' and not (visit and visit.scanned_at):
            messages.info(request, 'Scan your current shop QR first, then answer its questions to unlock the optional selfie.')
            return redirect('treasure_hunt:scan', pk=entry.hunt_id)
        if activity == 'selfie' and not visit.quiz_finished:
            messages.info(request, 'Answer your assigned shop question to unlock the optional Flick.')
            return redirect('treasure_hunt:questions', pk=entry.hunt_id)
        if activity == 'selfie':
            return redirect(upload_url(visit))
        return redirect('treasure_hunt:' + activity, pk=entry.hunt_id)
    return render(request, 'treasure_hunt/action.html', {
        'activity': activity, 'entries': entries,
        'hunts': open_hunts(),
    })


@require_safe
def detail(request, pk):
    hunt = get_object_or_404(open_hunts(), pk=pk)
    entry = Participation.objects.filter(hunt=hunt, user=request.user).first() if request.user.is_authenticated else None
    return render(request, 'treasure_hunt/detail.html', {'hunt': hunt, 'entry': entry, 'shop_count': hunt.stops.count()})


@login_required
@require_POST
def start(request, pk):
    with transaction.atomic():
        hunt = get_object_or_404(Hunt.objects.select_for_update(), pk=pk)
        allowed_hunt(hunt)
        if hunt.configuration_errors():
            return HttpResponseBadRequest('This hunt is not ready. Please contact the organiser.')
        entry, created = Participation.objects.get_or_create(hunt=hunt, user=request.user)
        if created:
            entry.selected_stop = hunt.stops.order_by('position').first()
            entry.save(update_fields=['selected_stop'])
    return redirect('treasure_hunt:progress', pk=pk)


@login_required
@require_safe
def progress(request, pk):
    entry = get_object_or_404(Participation.objects.select_related('hunt'), hunt_id=pk, user=request.user)
    stop = current_stop(entry)
    visit = entry.visits.filter(stop=stop).first() if stop else None
    popup = request.session.get('hunt_clue_popup', {})
    show_clue_popup = False
    if popup.get('hunt') == pk:
        request.session.pop('hunt_clue_popup', None)
        show_clue_popup = bool((entry.hunt.is_open or entry.completed_at) and entry.visits.filter(
            pk=popup.get('visit'), completed_at__isnull=False, flick__isnull=False).exists())
    completed = entry.visits.filter(completed_at__isnull=False).select_related('stop__shop').prefetch_related('point_events').order_by('stop__position')
    return render(request, 'treasure_hunt/progress.html', {
        'entry': entry, 'hunt': entry.hunt, 'stop': stop, 'visit': visit,
        'show_clue_popup': show_clue_popup,
        'clue_text': clue_text(entry, stop) if entry.hunt.is_open else '',
        'completed': completed, 'done': completed.count(), 'total': entry.hunt.stops.count(),
        **points_summary(entry), 'flick_upload_url': upload_url(visit) if visit and visit.quiz_finished else '',
    })


@login_required
@require_http_methods(['GET', 'POST'])
def scan(request, pk):
    entry = get_object_or_404(Participation.objects.select_related('hunt'), user=request.user, hunt_id=pk)
    allowed_hunt(entry.hunt)
    if not current_stop(entry):
        return redirect('treasure_hunt:progress', pk=pk)
    error = ''
    if request.method == 'POST':
        value = request.POST.get('qr_value', '').strip()
        try:
            parsed = urlsplit(value)
            if parsed.netloc:
                if parsed.scheme not in {'http', 'https'} or parsed.netloc != request.get_host():
                    raise ValueError
                prefix = '/treasure-hunt/check-in/'
                if not parsed.path.startswith(prefix) or parsed.query or parsed.fragment:
                    raise ValueError
                token = UUID(parsed.path[len(prefix):].strip('/'))
            else:
                token = UUID(value)
            stop = Stop.objects.get(qr_token=token, hunt=entry.hunt)
            if stop.pk != current_stop(entry).pk:
                raise ValueError
            return redirect('treasure_hunt:check_in', token=token)
        except (ValueError, Stop.DoesNotExist):
            error = 'This is not the QR code for your current shop. Follow your current clue and try again.'
    return render(request, 'treasure_hunt/scan.html', {'hunt': entry.hunt, 'entry': entry, 'error': error}, status=400 if error else 200)


@login_required
@require_http_methods(['GET', 'POST'])
def check_in(request, token):
    stop = get_object_or_404(Stop.objects.select_related('hunt', 'shop'), qr_token=token)
    with transaction.atomic():
        hunt = Hunt.objects.select_for_update().get(pk=stop.hunt_id)
        entry = Participation.objects.select_for_update().filter(hunt=hunt, user=request.user).first()
        if entry and entry.completed_at:
            messages.info(request, 'You have already completed this hunt. Your progress and points are saved; scanning again does not restart it.')
            return redirect('treasure_hunt:progress', pk=hunt.pk)
        allowed_hunt(hunt)
        if not entry:
            messages.info(request, 'Tap Start to join this hunt and see your first clue before scanning a shop QR.')
            return redirect('treasure_hunt:detail', pk=hunt.pk)
        next_stop = current_stop(entry) if entry else hunt.stops.order_by('position').first()
        if not next_stop or next_stop.pk != stop.pk:
            raise PermissionDenied('Complete your current shop before scanning another shop.')
        if request.method == 'POST':
            if hunt.configuration_errors():
                return HttpResponseBadRequest('This hunt is not ready. Please contact the organiser.')
            if not entry:
                entry = Participation.objects.create(hunt=hunt, user=request.user)
            visit, _ = Visit.objects.get_or_create(participation=entry, stop=stop)
            if not visit.scanned_at:
                visit.scanned_at = timezone.now()
                visit.save(update_fields=['scanned_at'])
            award_points(visit, 'qr')
            return redirect('treasure_hunt:questions', pk=hunt.pk)
    return render(request, 'treasure_hunt/check_in.html', {'stop': stop, 'hunt': hunt, 'entry': entry})


@login_required
@require_http_methods(['GET', 'POST'])
def questions(request, pk):
    with transaction.atomic():
        hunt = get_object_or_404(Hunt.objects.select_for_update(), pk=pk)
        allowed_hunt(hunt)
        entry = get_object_or_404(Participation.objects.select_for_update(), hunt=hunt, user=request.user)
        stop = current_stop(entry)
        if not stop:
            return redirect('treasure_hunt:progress', pk=pk)
        visit = get_object_or_404(Visit, participation=entry, stop=stop, scanned_at__isnull=False)
        if visit.quiz_finished:
            return redirect(upload_url(visit))
        items = list(stop.questions.order_by('position'))
        if not 1 <= len(items) <= 5:
            return HttpResponseBadRequest('This shop needs one to five configured questions. Contact the organiser.')
        if not visit.assigned_question_id:
            # Balance assignments across the pool, with random ties. Hunt row locking
            # serializes allocation so successive players receive different questions.
            pool = list(stop.questions.annotate(assignments=Count('assigned_visits')))
            minimum = min(q.assignments for q in pool)
            visit.assigned_question = choose_question([q for q in pool if q.assignments == minimum])
            visit.save(update_fields=['assigned_question'])
        items = [q for q in items if q.pk == visit.assigned_question_id]
        if not items:
            return HttpResponseBadRequest('Your assigned question is unavailable. Contact the organiser.')
        form = AnswersForm(request.POST if request.method == 'POST' else None, questions=items)
        if request.method == 'POST' and form.is_valid():
            now = timezone.now()
            if visit.last_answer_at and (now - visit.last_answer_at).total_seconds() < 2:
                form.add_error(None, 'Please wait a moment before trying again.')
            else:
                visit.answer_attempts += 1
                visit.last_answer_at = now
                correct = sum(form.cleaned_data[f'q_{q.pk}'] == q.correct_option for q in items)
                visit.quiz_submitted_at = now
                if correct == len(items):
                    visit.quiz_passed_at = now
                visit.save(update_fields=['answer_attempts', 'last_answer_at', 'quiz_passed_at', 'quiz_submitted_at'])
                if correct == len(items):
                    award_points(visit, 'quiz')
                    messages.success(request, 'Correct answer: +10 points. Continue to your Flick.')
                else:
                    deduct_wrong_answer(visit)
                    messages.warning(request, 'Wrong answer: 5 points deducted once. Continue to your Flick.')
                return redirect(upload_url(visit))
    return render(request, 'treasure_hunt/questions.html', {'hunt': hunt, 'entry': entry, 'stop': stop, 'form': form})


@login_required
@require_http_methods(['GET', 'POST'])
def selfie(request, pk, visit_id=None):
    form = SelfieForm(request.POST or None, request.FILES or None)
    # Validate images before holding database locks.
    valid = request.method == 'POST' and form.is_valid()
    stored = None
    try:
        with transaction.atomic():
            hunt = get_object_or_404(Hunt.objects.select_for_update(), pk=pk)
            allowed_hunt(hunt)
            entry = get_object_or_404(Participation.objects.select_for_update(), hunt=hunt, user=request.user)
            if visit_id:
                visit = get_object_or_404(Visit.objects.select_related('stop').filter(Q(quiz_submitted_at__isnull=False) | Q(quiz_passed_at__isnull=False)), pk=visit_id, participation=entry,
                    completed_at__isnull=False, scanned_at__isnull=False)
                if visit.selfie_status not in {'skipped', 'rejected'}:
                    return redirect('treasure_hunt:progress', pk=pk)
                stop = visit.stop
            else:
                stop = current_stop(entry)
                if not stop:
                    return redirect('treasure_hunt:progress', pk=pk)
                visit = get_object_or_404(Visit.objects.filter(Q(quiz_submitted_at__isnull=False) | Q(quiz_passed_at__isnull=False)), participation=entry, stop=stop, scanned_at__isnull=False)
            if request.method == 'POST' and request.POST.get('visit_id') and request.POST['visit_id'] != str(visit.pk):
                return HttpResponseBadRequest('This shop step changed. Return to your current hunt.')
            if valid:
                old_name = visit.selfie.name
                photo = form.cleaned_data['selfie']
                visit.selfie.save(photo.name, photo, save=False)
                stored = (visit.selfie.storage, visit.selfie.name)
                visit.selfie_status = 'pending'
                visit.skipped_at = visit.reviewed_at = visit.reviewed_by = None
                visit.review_note = ''
                visit.save(update_fields=['selfie', 'selfie_status', 'skipped_at', 'reviewed_at', 'reviewed_by', 'review_note'])
                finish_shop(entry, visit)
                if old_name:
                    storage = visit.selfie.storage
                    transaction.on_commit(lambda: storage.delete(old_name))
                messages.success(request, 'Selfie submitted. +10 points are pending Super Admin approval. Your next clue is ready.' if not entry.completed_at else 'Hunt completed! Your selfie points are pending Super Admin approval.')
                return redirect('treasure_hunt:progress', pk=pk)
    except Exception:
        if stored:
            stored[0].delete(stored[1])
        raise
    return render(request, 'treasure_hunt/selfie.html', {'hunt': hunt, 'entry': entry, 'stop': stop, 'visit': visit, 'form': form, 'resubmitting': bool(visit_id)})


@login_required
@require_POST
def skip_selfie(request, pk):
    with transaction.atomic():
        hunt = get_object_or_404(Hunt.objects.select_for_update(), pk=pk)
        allowed_hunt(hunt)
        entry = get_object_or_404(Participation.objects.select_for_update(), hunt=hunt, user=request.user)
        stop = current_stop(entry)
        if not stop:
            return redirect('treasure_hunt:progress', pk=pk)
        visit = get_object_or_404(Visit.objects.filter(Q(quiz_submitted_at__isnull=False) | Q(quiz_passed_at__isnull=False)), participation=entry, stop=stop, scanned_at__isnull=False)
        if request.POST.get('visit_id') and request.POST['visit_id'] != str(visit.pk):
            return HttpResponseBadRequest('This shop step changed. Return to your current hunt.')
        visit.selfie_status = 'skipped'
        visit.skipped_at = timezone.now()
        visit.save(update_fields=['selfie_status', 'skipped_at'])
        finish_shop(entry, visit)
        messages.success(request, 'Selfie skipped. Your QR and quiz points are saved. You can add a selfie later for approval.')
    return redirect('treasure_hunt:progress', pk=pk)


@require_safe
def ranking(request, pk):
    hunt = get_object_or_404(Hunt, pk=pk)
    entry = Participation.objects.filter(hunt=hunt, user=request.user).first() if request.user.is_authenticated else None
    if not hunt.active and not entry and not is_manager(request.user):
        raise PermissionDenied
    rows = scoreboard(hunt).filter(earned__gt=0)[:100]
    return render(request, 'treasure_hunt/ranking.html', {'hunt': hunt, 'entry': entry, 'rows': rows,
        **(points_summary(entry) if entry else {})})


@login_required
@require_safe
def selfie_image(request, visit_id):
    visit = get_object_or_404(Visit.objects.select_related('participation'), pk=visit_id)
    if visit.participation.user_id != request.user.pk and not is_manager(request.user):
        raise PermissionDenied
    if not visit.selfie:
        return HttpResponse(status=404)
    try:
        response = FileResponse(visit.selfie.open('rb'), content_type='image/jpeg')
    except FileNotFoundError:
        return HttpResponse(status=404)
    response['Cache-Control'] = 'private, no-store'
    response['X-Content-Type-Options'] = 'nosniff'
    return response


@manager_only
@require_http_methods(['GET', 'POST'])
def manage(request):
    form = HuntForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        hunt = form.save()
        from .workflow import audit
        audit(request, hunt, 'hunt_create')
        return redirect('treasure_hunt:manage_hunt', pk=hunt.pk)
    return render(request, 'treasure_hunt/manage.html', {'hunts': Hunt.objects.annotate(player_count=Count('participations', distinct=True)), 'form': form})


@manager_only
@require_http_methods(['GET', 'POST'])
def manage_hunt(request, pk):
    from .workflow import audit
    hunt = get_object_or_404(Hunt, pk=pk)
    form = HuntForm(instance=hunt)
    if request.method == 'POST':
        with transaction.atomic():
            hunt = Hunt.objects.select_for_update().get(pk=pk)
            action = request.POST.get('action')
            if hunt.deleted_at:
                raise PermissionDenied('Deleted hunts are read-only. Saved points and history remain available.')
            if action in {'publish', 'start'}:
                if hunt.is_closed:
                    messages.error(request, 'This hunt is closed. Create a new hunt; restarting cannot reset the 60-day limit.')
                    return redirect('treasure_hunt:manage_hunt', pk=pk)
                errors = hunt.configuration_errors()
                if errors:
                    for error in errors:
                        messages.error(request, error)
                else:
                    hunt.active = True
                    if not hunt.starts_at:
                        hunt.starts_at = timezone.now()
                    if not hunt.closes_at:
                        hunt.closes_at = hunt.starts_at + timedelta(days=60)
                    hunt.save(update_fields=['active', 'starts_at', 'closes_at'])
                    audit(request, hunt, 'hunt_start', {'closes_at': hunt.closes_at.isoformat()})
                    messages.success(request, 'Treasure Hunt started/scheduled. It closes automatically 60 days after its start time.')
            elif action == 'close':
                hunt.active = False
                hunt.closed_at = hunt.closed_at or timezone.now()
                hunt.save(update_fields=['active', 'closed_at'])
                audit(request, hunt, 'hunt_close')
                messages.success(request, 'Hunt closed. Progress, points and pending Flick reviews are preserved.')
            elif action == 'pause':
                hunt.active = False
                hunt.save(update_fields=['active'])
                audit(request, hunt, 'hunt_pause')
                messages.success(request, 'Treasure Hunt paused. Participant progress is retained.')
            elif action == 'save':
                if not editable(hunt):
                    raise PermissionDenied('Hunt content is locked once participants start. Create a new hunt for a different route.')
                form = HuntForm(request.POST, instance=hunt)
                if form.is_valid():
                    form.save()
                else:
                    return render(request, 'treasure_hunt/manage_hunt.html', {'hunt': hunt, 'form': form, 'editable': True, 'stops': hunt.stops.select_related('shop')})
            else:
                return HttpResponseBadRequest('Unknown action.')
        return redirect('treasure_hunt:manage_hunt', pk=pk)
    entries = hunt.participations.select_related('user').annotate(
        done=Count('visits', filter=Q(visits__completed_at__isnull=False), distinct=True),
        earned=Coalesce(Sum('visits__point_events__amount'), Value(0), output_field=IntegerField()),
        pending_selfies=Count('visits', filter=Q(visits__selfie_status='pending') | Q(visits__flick__moderation_status='pending'), distinct=True),
    ).order_by('-started_at')[:100]
    return render(request, 'treasure_hunt/manage_hunt.html', {'hunt': hunt, 'form': form, 'editable': editable(hunt), 'stops': hunt.stops.select_related('shop').prefetch_related('questions'), 'entries': entries})


@manager_only
@require_http_methods(['GET', 'POST'])
def manage_stop(request, pk, stop_id=None):
    hunt = get_object_or_404(Hunt, pk=pk)
    if not editable(hunt):
        raise PermissionDenied('Pause the hunt before editing. Routes with participants are locked; create a new hunt to make changes.')
    from django.db.models import Max
    stop = get_object_or_404(Stop, pk=stop_id, hunt=hunt) if stop_id else Stop(hunt=hunt, position=(hunt.stops.aggregate(last=Max('position'))['last'] or 0) + 1)
    initial = list(stop.questions.order_by('position').values('text', 'option_a', 'option_b', 'option_c', 'option_d', 'correct_option')) if stop.pk else []
    form = StopForm(request.POST or None, instance=stop, hunt=hunt)
    questions_form = QuestionSet(request.POST or None, initial=initial, prefix='questions')
    if request.method == 'POST' and form.is_valid() and questions_form.is_valid():
        try:
            with transaction.atomic():
                locked = Hunt.objects.select_for_update().get(pk=pk)
                if not editable(locked):
                    raise PermissionDenied('This hunt is no longer editable.')
                # Recheck uniqueness under the same lock used by publish/start.
                form.instance.shop_name = form.instance.shop.company_name
                form.instance.full_clean()
                stop = form.save()
                saved_questions = [data for data in questions_form.cleaned_data if data]
                stop.questions.filter(position__gt=len(saved_questions)).delete()
                for position, data in enumerate(saved_questions, 1):
                    Question.objects.update_or_create(stop=stop, position=position, defaults=data)
            return redirect('treasure_hunt:manage_hunt', pk=pk)
        except ValidationError as exc:
            for field, errors in getattr(exc, 'message_dict', {'__all__': exc.messages}).items():
                for error in errors:
                    form.add_error(field if field in form.fields else None, error)
    return render(request, 'treasure_hunt/manage_stop.html', {'hunt': hunt, 'form': form, 'question_forms': questions_form, 'stop': stop})


@manager_only
@require_safe
def print_qr(request, stop_id):
    stop = get_object_or_404(Stop.objects.select_related('shop', 'hunt'), pk=stop_id)
    url = request.build_absolute_uri(reverse('treasure_hunt:check_in', args=[stop.qr_token]))
    return render(request, 'treasure_hunt/print_qr.html', {'stop': stop, 'qr_url': url})


@manager_only
@require_safe
def qr_image(request, stop_id):
    stop = get_object_or_404(Stop, pk=stop_id)
    url = request.build_absolute_uri(reverse('treasure_hunt:check_in', args=[stop.qr_token]))
    content = io.BytesIO()
    qrcode.make(url).save(content, format='PNG')
    response = HttpResponse(content.getvalue(), content_type='image/png')
    response['Cache-Control'] = 'private, no-store'
    return response


@manager_only
@require_safe
def participant(request, entry_id):
    entry = get_object_or_404(Participation.objects.select_related('user', 'hunt'), pk=entry_id)
    visits = entry.visits.select_related('stop__shop').prefetch_related('point_events').order_by('stop__position')
    return render(request, 'treasure_hunt/participant.html', {'entry': entry, 'hunt': entry.hunt, 'visits': visits, **points_summary(entry)})


@manager_only
@require_POST
def review_selfie(request, visit_id):
    target = get_object_or_404(Visit.objects.select_related('participation'), pk=visit_id)
    action = request.POST.get('decision')
    if action not in {'approve', 'reject'}:
        return HttpResponseBadRequest('Choose approve or reject.')
    with transaction.atomic():
        Hunt.objects.select_for_update().get(pk=target.participation.hunt_id)
        entry = Participation.objects.select_for_update().get(pk=target.participation_id)
        visit = Visit.objects.select_for_update().get(pk=target.pk)
        if visit.selfie_status == 'pending' and visit.selfie and visit.completed_at and visit.scanned_at and visit.quiz_finished:
            visit.selfie_status = 'approved' if action == 'approve' else 'rejected'
            visit.reviewed_at, visit.reviewed_by = timezone.now(), request.user
            visit.review_note = request.POST.get('note', '').strip()[:500]
            visit.save(update_fields=['selfie_status', 'reviewed_at', 'reviewed_by', 'review_note'])
            if action == 'approve':
                award_points(visit, 'selfie')
            messages.success(request, 'Selfie approved: +10 points awarded.' if action == 'approve' else 'Selfie needs a new photo. No selfie points awarded.')
        else:
            messages.info(request, 'This selfie has already been reviewed or is not awaiting review.')
    return redirect('treasure_hunt:participant', entry_id=entry.pk)


@login_required
@require_http_methods(['GET', 'POST'])
def play(request):
    if request.method == 'POST':
        try:
            hunt_id = int(request.POST.get('hunt', ''))
        except (TypeError, ValueError):
            return HttpResponseBadRequest('Choose an available hunt.')
        return start(request, pk=hunt_id)
    available = open_hunts().filter(pincode='600073')
    entry = Participation.objects.filter(user=request.user, hunt__in=available).order_by('-started_at', '-pk').first()
    if entry:
        return redirect('treasure_hunt:progress', pk=entry.hunt_id)
    choices = []
    for hunt in available.prefetch_related('stops__questions', 'stops__shop__user'):
        if hunt.configuration_errors():
            continue
        stop = hunt.stops.order_by('position').first()
        if stop:
            choices.append({'hunt': hunt, 'clue': hunt.first_clue or stop.clue})
    return render(request, 'treasure_hunt/play.html', {'choices': choices, 'landing_only': True, 'show_play_nav': True})
