from urllib.parse import quote
from uuid import UUID
from time import time
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Count
from django.http import HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST, require_safe, require_http_methods
from django.utils import timezone
from treasure_hunt.views import manager_only, is_manager
from .models import Challenge, Question, Run, Attempt, ShareCredit
from .forms import ChallengeForm, QuestionForm
from .services import assign_question, submit_answer, user_score, run_score, referral_stats, sharing_bonus_pending


def signup_url(path):
    return reverse('treasure_hunt:account') + '?intent=participate&return_to=' + quote(path, safe='')


def pending_invitation(request, challenge_id):
    """Keep the first valid invitation through login and lobby navigation."""
    key = 'relay_invite_' + str(challenge_id)
    value = request.session.get(key)
    if not isinstance(value, dict):
        return None
    try:
        if time() - float(value['seen']) > 7 * 86400:
            request.session.pop(key, None)
            return None
        token = UUID(value['token'])
    except (ValueError, TypeError, KeyError):
        request.session.pop(key, None)
        return None
    inviter = Run.objects.filter(share_token=token, challenge_id=challenge_id, user__is_active=True).first()
    if not inviter or not inviter.answer_credits.exists():
        request.session.pop(key, None)
        return None
    return inviter

@require_safe
def index(request):
    entries = Run.objects.filter(user=request.user).select_related('challenge') if request.user.is_authenticated else []
    entries = list(entries)
    by_challenge = {entry.challenge_id: entry for entry in entries}
    challenges = list(Challenge.objects.filter(active=True).annotate(question_count=Count('questions')))
    for challenge in challenges:
        challenge.player_entry = by_challenge.get(challenge.pk)
    return render(request, 'relay_quiz/index.html', {'challenges': challenges, 'entries': entries, 'score': user_score(request.user), 'referrals': referral_stats(request.user), 'manager': is_manager(request.user)})

@require_safe
def detail(request, pk, token=None):
    challenge = get_object_or_404(Challenge, pk=pk)
    entry = Run.objects.filter(challenge=challenge, user=request.user).first() if request.user.is_authenticated else None
    if not challenge.active and not entry and not is_manager(request.user):
        from django.http import Http404
        raise Http404
    inviter = None
    eligible = not entry or (not entry.inviter_id and not ShareCredit.objects.filter(recipient=entry).exists())
    if token:
        inviter = get_object_or_404(Run, share_token=token, challenge=challenge, user__is_active=True)
        if not inviter.answer_credits.exists():
            from django.http import Http404
            raise Http404
        if eligible and (not request.user.is_authenticated or inviter.user_id != request.user.pk) and not pending_invitation(request, pk):
            request.session['relay_invite_' + str(pk)] = {'token': str(inviter.share_token), 'seen': time()}
    elif eligible:
        inviter = pending_invitation(request, pk)
    if eligible:
        remembered = pending_invitation(request, pk)
        if remembered and (not request.user.is_authenticated or remembered.user_id != request.user.pk):
            inviter = remembered
    can_accept = bool(eligible and inviter and challenge.is_open and (not request.user.is_authenticated or inviter.user_id != request.user.pk))
    return render(request, 'relay_quiz/detail.html', {'challenge': challenge, 'entry': entry, 'inviter': inviter, 'can_accept': can_accept, 'signup_url': signup_url(request.path)})

@require_safe
def invite(request, token):
    inviter = get_object_or_404(Run, share_token=token, user__is_active=True)
    return detail(request, pk=inviter.challenge_id, token=token)

@login_required
@require_POST
def start(request, pk):
    with transaction.atomic():
        challenge = get_object_or_404(Challenge.objects.select_for_update(), pk=pk)
        if not challenge.is_open or not challenge.questions.filter(active=True).exists():
            messages.info(request, 'This challenge is not open yet. Your points stay saved.')
            return redirect('relay_quiz:index')
        inviter = pending_invitation(request, pk)
        value = request.POST.get('invite', '')
        if value and not inviter:
            try:
                token = UUID(value)
            except (ValueError, TypeError):
                return HttpResponseBadRequest('Invalid challenge link.')
            inviter = Run.objects.filter(share_token=token, challenge=challenge, user__is_active=True).exclude(user=request.user).first()
            if inviter and not inviter.answer_credits.exists(): inviter = None
        if inviter and inviter.user_id == request.user.pk:
            inviter = None
        entry, created = Run.objects.get_or_create(challenge=challenge, user=request.user, defaults={'inviter': inviter, 'invited_at': timezone.now() if inviter else None, 'answer_points': challenge.answer_points, 'share_points': challenge.share_points})
        entry = Run.objects.select_for_update().get(pk=entry.pk)
        newly_linked = created and bool(entry.inviter_id)
        if inviter and not entry.inviter_id and not ShareCredit.objects.filter(recipient=entry).exists():
            entry.inviter = inviter
            entry.invited_at = timezone.now()
            entry.save(update_fields=['inviter', 'invited_at'])
            newly_linked = True
        if not entry.current_attempt_id or (newly_linked and entry.current_attempt.answered_at):
            assign_question(entry)
        request.session.pop('relay_invite_' + str(pk), None)
        if newly_linked:
            messages.success(request, 'Invitation accepted. Your next correct answer will earn your friend a sharing bonus once in this relay.')
    return redirect('relay_quiz:progress', pk=pk)

@login_required
@require_safe
def progress(request, pk):
    entry = get_object_or_404(Run.objects.select_related('challenge', 'current_attempt__question'), user=request.user, challenge_id=pk)
    attempt = entry.current_attempt
    if attempt and attempt.run_id != entry.pk:
        return HttpResponseBadRequest('Return to the challenge to continue.')
    active_ids = set(entry.challenge.questions.filter(active=True).values_list('pk', flat=True))
    solved = set(entry.answer_credits.values_list('question_id', flat=True))
    referral_pending = sharing_bonus_pending(entry)
    complete = bool(active_ids and active_ids.issubset(solved) and not referral_pending)
    share_url = settings.SITE_URL.rstrip('/') + reverse('relay_quiz:invite', args=[entry.share_token]) if solved else ''
    text = 'Join my Relay Quiz Challenge: ' + entry.challenge.title + ' ' + share_url
    options = [(letter, getattr(attempt.question, 'option_' + letter.lower())) for letter in 'ABCD'] if attempt else []
    result_token = request.session.pop('relay_result_' + str(pk), None)
    answer_result = None
    if result_token:
        try:
            answer_result = entry.attempts.filter(pk=UUID(result_token), answered_at__isnull=False).first()
        except (ValueError, TypeError):
            pass
    return render(request, 'relay_quiz/progress.html', {'challenge': entry.challenge, 'entry': entry, 'attempt': attempt, 'answer_result': answer_result, 'options': options, 'score': run_score(entry), 'solved': len(solved & active_ids), 'total': len(active_ids), 'complete': complete, 'referral_pending': referral_pending, 'share_url': share_url, 'whatsapp_url': 'https://wa.me/?text=' + quote(text, safe=''), 'friends': entry.share_credits.count(), 'referrals': referral_stats(request.user, entry)})

@login_required
@require_POST
def next_question(request, pk):
    with transaction.atomic():
        challenge = get_object_or_404(Challenge.objects.select_for_update(), pk=pk)
        entry = get_object_or_404(Run.objects.select_for_update().select_related('current_attempt__question'), challenge=challenge, user=request.user)
        if not challenge.is_open:
            messages.info(request, 'This challenge is not open for play. Your points stay saved.')
        else:
            assign_question(entry)
    return redirect('relay_quiz:progress', pk=pk)

@login_required
@require_POST
def answer(request, pk):
    from jobs.views import _rate_limit
    if not _rate_limit('relay-answer:' + str(request.user.pk), 60, 60):
        from django.http import HttpResponse
        return HttpResponse('Please wait a minute before answering again.', status=429)
    try:
        with transaction.atomic():
            challenge = get_object_or_404(Challenge.objects.select_for_update(), pk=pk)
            entry = get_object_or_404(Run.objects.select_for_update().select_related('current_attempt__question', 'inviter__user'), challenge=challenge, user=request.user)
            if not challenge.is_open:
                messages.info(request, 'This challenge is not open for play. Your points stay saved.')
                return redirect('relay_quiz:progress', pk=pk)
            try:
                attempt_id = UUID(request.POST.get('attempt', ''))
            except (ValueError, TypeError):
                return HttpResponseBadRequest('Invalid question. Return to the challenge.')
            attempt = get_object_or_404(Attempt.objects.select_related('question'), pk=attempt_id, run=entry)
            changed = submit_answer(entry, attempt, request.POST.get('answer', ''))
            if changed:
                if attempt.correct:
                    messages.success(request, f'Correct! +{attempt.awarded_points} points.' if attempt.awarded_points else 'Correct. You already earned points for this question.')
                else:
                    messages.info(request, 'Not quite. No points deducted. Try this different question.')
        if changed:
            request.session['relay_result_' + str(pk)] = str(attempt.pk)
    except ValidationError as error:
        messages.error(request, error.messages[0])
    return redirect('relay_quiz:progress', pk=pk)

@manager_only
@require_http_methods(['GET', 'POST'])
def manage(request):
    form = ChallengeForm(request.POST or None, request.FILES or None)
    if request.method == 'POST' and form.is_valid():
        challenge = form.save()
        messages.success(request, 'Draft created. Add at least two questions, then publish.')
        return redirect('relay_quiz:manage_challenge', pk=challenge.pk)
    return render(request, 'relay_quiz/manage.html', {'form': form, 'challenges': Challenge.objects.annotate(player_count=Count('runs'))})

@manager_only
@require_http_methods(['GET', 'POST'])
def manage_challenge(request, pk):
    with transaction.atomic():
        challenge = get_object_or_404(Challenge.objects.select_for_update(), pk=pk)
        old_name, storage = challenge.cover_image.name, challenge.cover_image.storage
        form = ChallengeForm(request.POST or None, request.FILES or None, instance=challenge)
        if request.method == 'POST' and form.is_valid():
            form.save()
            if old_name and old_name != challenge.cover_image.name and old_name.startswith('relay_covers/'):
                transaction.on_commit(lambda: storage.delete(old_name))
            messages.success(request, 'Challenge settings saved. New scoring rates apply to new participants.')
            return redirect('relay_quiz:manage_challenge', pk=pk)
    return render(request, 'relay_quiz/manage_challenge.html', {'challenge': challenge, 'form': form, 'questions': challenge.questions.all(), 'players': challenge.runs.count(), 'answers': Attempt.objects.filter(run__challenge=challenge, answered_at__isnull=False).count()})

@manager_only
@require_http_methods(['GET', 'POST'])
def manage_question(request, pk, question_id=None):
    with transaction.atomic():
        challenge = get_object_or_404(Challenge.objects.select_for_update(), pk=pk)
        item = get_object_or_404(Question, pk=question_id, challenge=challenge) if question_id else Question(challenge=challenge)
        old_name, storage = item.image.name, item.image.storage
        form = QuestionForm(request.POST or None, request.FILES or None, instance=item)
        if request.method == 'POST' and form.is_valid():
            remaining = challenge.questions.filter(active=True).exclude(pk=item.pk).count() + int(form.cleaned_data['active'])
            if challenge.active and remaining < 2:
                form.add_error('active', 'Keep at least two active questions, or pause the challenge first.')
            else:
                saved = form.save()
                if old_name and old_name != saved.image.name and old_name.startswith('relay_questions/'):
                    transaction.on_commit(lambda: storage.delete(old_name))
                messages.success(request, 'Question saved.')
                return redirect('relay_quiz:manage_challenge', pk=pk)
    return render(request, 'relay_quiz/manage_question.html', {'challenge': challenge, 'form': form, 'item': item})
