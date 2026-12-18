"""Owner proposals, Super Admin decisions and participant clue switching."""
import io
import qrcode
from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Q, Max, Case, When, IntegerField
from django.http import HttpResponseBadRequest, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_POST

from jobs.models import CompanyProfile, AdminActivity, UserNotification, User
from .models import Hunt, Stop, Question, Participation, ShopSubmission, Visit
from .forms import QuestionSet, StopForm
from . import views as game


def accepting_hunts():
    return Hunt.objects.filter(deleted_at__isnull=True, closed_at__isnull=True).filter(Q(closes_at__isnull=True) | Q(closes_at__gt=timezone.now()))


class ProposalForm(forms.Form):
    hunt = forms.ModelChoiceField(queryset=Hunt.objects.none(), empty_label=None)
    clue = forms.CharField(max_length=2000, widget=forms.Textarea(attrs={'rows': 4}),
        help_text='A clue that leads participants to your shop. Do not reveal another shop or its answers.')

    def __init__(self, *args, shop, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['hunt'].queryset = accepting_hunts().filter(pincode=shop.user.pincode)
        first_hunt = self.fields['hunt'].queryset.first()
        if first_hunt:
            self.initial.setdefault('hunt', first_hunt.pk)


class ReviewForm(forms.Form):
    decision = forms.ChoiceField(choices=[('approve', 'Approve'), ('reject', 'Reject')])
    position = forms.IntegerField(required=False, min_value=1, max_value=65535,
        help_text='Required for approval. Use an unused positive route position.')
    note = forms.CharField(required=False, max_length=2000, widget=forms.Textarea(attrs={'rows': 3}))
    review_token = forms.CharField(widget=forms.HiddenInput)

    def clean(self):
        data = super().clean()
        if data.get('decision') == 'approve' and not data.get('position'):
            self.add_error('position', 'Choose a route position before approving.')
        if data.get('decision') == 'reject' and len(data.get('note', '').strip()) < 5:
            self.add_error('note', 'Explain why this shop submission was rejected.')
        return data


class DeleteForm(forms.Form):
    confirmation = forms.CharField(label='Type DELETE to permanently delete this hunt')

    def clean_confirmation(self):
        value = self.cleaned_data['confirmation']
        if value != 'DELETE':
            raise forms.ValidationError('Type DELETE exactly.')
        return value


def audit(request, hunt, action, details=None):
    AdminActivity.objects.create(actor=request.user, actor_name=request.user.username,
        section='treasure_hunt', action=action, target_id=str(hunt.pk), target_name=hunt.title,
        details=details or {})


@login_required
@require_http_methods(['GET', 'POST'])
def owner_submit(request):
    shop = CompanyProfile.objects.select_related('user').filter(user=request.user,
        user__is_active=True, user__pincode='600073').exclude(company_name='').first()
    if not shop:
        return render(request, 'treasure_hunt/owner_submit.html', {'needs_business': True}, status=403)
    form = ProposalForm(request.POST if request.method == 'POST' else None, shop=shop)
    questions = QuestionSet(request.POST if request.method == 'POST' else None, prefix='questions')
    if request.method == 'POST' and form.is_valid() and questions.is_valid():
        with transaction.atomic():
            hunt = Hunt.objects.select_for_update().get(pk=form.cleaned_data['hunt'].pk)
            if not accepting_hunts().filter(pk=hunt.pk).exists():
                form.add_error('hunt', 'This hunt is closed and no longer accepts shop submissions.')
            elif hunt.stops.filter(shop=shop).exists():
                form.add_error('hunt', 'Your shop is already part of this route.')
            else:
                submission = ShopSubmission.objects.select_for_update().filter(hunt=hunt, shop=shop).first()
                if submission and submission.status != 'rejected':
                    form.add_error('hunt', 'Your shop is already awaiting review or approved. Check its status below.')
                else:
                    submission = submission or ShopSubmission(hunt=hunt, shop=shop, submitted_by=request.user)
                    submission.shop_name = shop.company_name
                    submission.clue = form.cleaned_data['clue']
                    submission.questions = [data for data in questions.cleaned_data if data]
                    submission.status = 'pending'
                    submission.review_note = ''
                    submission.reviewed_by = submission.reviewed_at = None
                    submission.save()
                    reviewers = User.objects.filter(is_active=True).filter(Q(is_superuser=True) | Q(admin_role='super_admin'))
                    UserNotification.objects.bulk_create([UserNotification(user=admin,
                        title='Treasure Hunt shop awaiting approval',
                        message=f'{submission.shop_name} submitted a clue and {len(submission.questions)} question(s) for {hunt.title}.',
                        link=reverse('treasure_hunt:review_submission', args=[submission.pk])) for admin in reviewers])
                    audit(request, hunt, 'hunt_shop_submitted', {'submission': submission.pk,
                        'shop_name': submission.shop_name, 'questions': len(submission.questions)})
                    messages.success(request, 'Shop clue and questions submitted. Super Admin will review and set your position.')
                    return redirect('treasure_hunt:owner_submit')
    submissions = ShopSubmission.objects.filter(submitted_by=request.user).select_related('hunt', 'approved_stop')
    return render(request, 'treasure_hunt/owner_submit.html', {
        'shop': shop, 'form': form, 'question_forms': questions, 'submissions': submissions,
        'accepting_registration': form.fields['hunt'].queryset.exists()})


@game.manager_only
@require_http_methods(['GET'])
def submission_queue(request):
    submissions = ShopSubmission.objects.select_related('hunt', 'shop', 'submitted_by').annotate(review_order=Case(When(status='pending', then=0), When(status='rejected', then=1), default=2, output_field=IntegerField())).order_by('review_order', '-updated_at')
    return render(request, 'treasure_hunt/submissions.html', {'submissions': submissions, 'pending_count': submissions.filter(status='pending').count()})


def review_token(request, submission):
    return signing.dumps({'submission': submission.pk, 'reviewer': request.user.pk,
        'version': submission.updated_at.isoformat()}, salt='hunt-shop-review')


@game.manager_only
@require_http_methods(['GET', 'POST'])
def review_submission(request, pk):
    submission = get_object_or_404(ShopSubmission.objects.select_related('hunt', 'shop'), pk=pk)
    position = (submission.hunt.stops.aggregate(last=Max('position'))['last'] or 0) + 1
    form = ReviewForm(request.POST if request.method == 'POST' else None,
        initial={'review_token': review_token(request, submission), 'position': position})
    status = 200
    if request.method == 'POST' and form.is_valid():
        with transaction.atomic():
            hunt = Hunt.objects.select_for_update().get(pk=submission.hunt_id)
            submission = ShopSubmission.objects.select_for_update().get(pk=pk)
            try:
                token = signing.loads(form.cleaned_data['review_token'], salt='hunt-shop-review', max_age=1800)
                if token != {'submission': pk, 'reviewer': request.user.pk, 'version': submission.updated_at.isoformat()}:
                    raise signing.BadSignature
            except signing.BadSignature:
                form.add_error(None, 'This review changed or expired. Refresh and review the current submission.')
                status = 409
            else:
                if hunt.deleted_at or submission.status != 'pending':
                    form.add_error(None, 'This submission is no longer awaiting a decision.')
                    status = 409
                elif form.cleaned_data['decision'] == 'reject':
                    submission.status = 'rejected'
                elif not game.editable(hunt):
                    form.add_error(None, 'Pause before approval. Routes with participants or closed hunts cannot change.')
                elif not submission.shop:
                    form.add_error(None, 'This business account no longer exists.')
                else:
                    stop_form = StopForm({'shop': submission.shop_id, 'position': form.cleaned_data['position'],
                                          'clue': submission.clue}, hunt=hunt)
                    records = submission.questions
                    data = {'questions-TOTAL_FORMS': len(records), 'questions-INITIAL_FORMS': 0}
                    for i, record in enumerate(records):
                        data.update({f'questions-{i}-{key}': value for key, value in record.items()})
                    validated = QuestionSet(data, prefix='questions')
                    if not stop_form.is_valid():
                        for errors in stop_form.errors.values():
                            for error in errors:
                                form.add_error('position' if 'position' in stop_form.errors else None, error)
                    elif not validated.is_valid():
                        form.add_error(None, 'The question set is invalid. Reject it and ask the owner to resubmit.')
                    else:
                        stop = stop_form.save()
                        for i, question in enumerate([q for q in validated.cleaned_data if q], 1):
                            Question.objects.create(stop=stop, position=i, **question)
                        submission.approved_stop = stop
                        submission.status = 'approved'
                if not form.errors:
                    submission.review_note = form.cleaned_data['note']
                    submission.reviewed_by = request.user
                    submission.reviewed_at = timezone.now()
                    submission.save()
                    if submission.status == 'approved':
                        UserNotification.objects.get_or_create(user=submission.submitted_by,
                            title='Treasure Hunt shop approved',
                            link=reverse('treasure_hunt:owner_qr', args=[submission.pk]),
                            defaults={'notif_type': 'success', 'message':
                                f'{submission.shop_name} is approved for {hunt.title}. Your shop QR is ready.'})
                    UserNotification.objects.filter(title='Treasure Hunt shop awaiting approval',
                        link=reverse('treasure_hunt:review_submission', args=[submission.pk])).update(is_read=True)
                    audit(request, hunt, 'hunt_shop_' + submission.status,
                          {'submission': submission.pk, 'position': form.cleaned_data.get('position'), 'note': submission.review_note})
                    messages.success(request, 'Shop submission ' + submission.status + '.')
                    return redirect('treasure_hunt:manage_hunt', pk=hunt.pk)
    return render(request, 'treasure_hunt/review_submission.html', {
        'submission': submission, 'hunt': submission.hunt, 'form': form,
        'reviewable': submission.status == 'pending' and not submission.hunt.deleted_at}, status=status)


@login_required
@require_http_methods(['GET'])
def owner_qr(request, pk):
    submission = get_object_or_404(ShopSubmission.objects.select_related('approved_stop', 'hunt'),
        pk=pk, submitted_by=request.user, shop__user=request.user, status='approved',
        approved_stop__isnull=False, hunt__deleted_at__isnull=True)
    stop = submission.approved_stop
    url = request.build_absolute_uri(reverse('treasure_hunt:check_in', args=[stop.qr_token]))
    if request.GET.get('format') == 'image':
        image = io.BytesIO()
        qrcode.make(url).save(image, format='PNG')
        response = HttpResponse(image.getvalue(), content_type='image/png')
    else:
        response = render(request, 'treasure_hunt/owner_qr.html', {'submission': submission, 'qr_url': url})
    response['Cache-Control'] = 'private, no-store'
    return response


@login_required
@require_POST
def change_clue(request, pk):
    with transaction.atomic():
        hunt = get_object_or_404(Hunt.objects.select_for_update(), pk=pk)
        game.allowed_hunt(hunt)
        entry = get_object_or_404(Participation.objects.select_for_update(), hunt=hunt, user=request.user)
        current = game.current_stop(entry)
        if not current or entry.completed_at:
            return redirect('treasure_hunt:progress', pk=pk)
        if entry.visits.filter(stop=current, scanned_at__isnull=False, completed_at__isnull=True).exists():
            return HttpResponseBadRequest('Finish this shop step before changing the clue. Your scan and points are saved.')
        done = entry.visits.filter(completed_at__isnull=False).values('stop_id')
        remaining = hunt.stops.exclude(pk__in=done).exclude(pk=current.pk)
        selected = remaining.filter(position__gt=current.position).order_by('position').first() or remaining.order_by('position').first()
        if selected:
            entry.selected_stop = selected
            entry.save(update_fields=['selected_stop'])
            messages.info(request, 'Clue changed. The skipped shop remains unfinished and will return later. No points deducted.')
        else:
            messages.info(request, 'This is your last unfinished shop. Follow its clue to complete the hunt.')
    return redirect('treasure_hunt:progress', pk=pk)


@game.manager_only
@require_http_methods(['GET', 'POST'])
def delete_hunt(request, pk):
    hunt = get_object_or_404(Hunt, pk=pk)
    form = DeleteForm(request.POST if request.method == 'POST' else None)
    if request.method == 'POST' and form.is_valid():
        with transaction.atomic():
            hunt = Hunt.objects.select_for_update().get(pk=pk)
            # Delete visits first because their stop relation deliberately uses PROTECT.
            # Their point events cascade; private files are removed on commit by signals.
            audit(request, hunt, 'hunt_delete', {'permanent': True,
                'participants_deleted': hunt.participations.count(),
                'shops_deleted': hunt.stops.count()})
            notice_links = [reverse('treasure_hunt:owner_qr', args=[pk])
                for pk in hunt.shop_submissions.values_list('pk', flat=True)]
            notice_links += [reverse('treasure_hunt:review_submission', args=[sid])
                for sid in hunt.shop_submissions.values_list('pk', flat=True)]
            UserNotification.objects.filter(title__in=['Treasure Hunt shop approved', 'Treasure Hunt shop awaiting approval'], link__in=notice_links).delete()
            Visit.objects.filter(participation__hunt=hunt).delete()
            hunt.participations.all().delete()
            hunt.delete()
        messages.success(request, 'Hunt permanently deleted, including its progress, points, questions and shop submissions.')
        return redirect('treasure_hunt:manage')
    return render(request, 'treasure_hunt/delete.html', {'hunt': hunt, 'form': form},
                  status=400 if request.method == 'POST' else 200)


@login_required
@require_http_methods(['GET', 'POST'])
def approval_notice(request):
    # Only this owner's currently approved, existing shops can produce a popup.
    ids = ShopSubmission.objects.filter(submitted_by=request.user, status='approved',
        hunt__deleted_at__isnull=True, approved_stop__isnull=False).values_list('pk', flat=True)
    links = [reverse('treasure_hunt:owner_qr', args=[pk]) for pk in ids]
    notices = UserNotification.objects.filter(user=request.user,
        title='Treasure Hunt shop approved', link__in=links)
    if request.method == 'POST':
        try:
            notice_id = int(request.POST.get('notification', ''))
        except (ValueError, TypeError):
            return HttpResponseBadRequest('Invalid notification.')
        notice = get_object_or_404(notices, pk=notice_id)
        notices.filter(pk=notice.pk).update(is_read=True)
        return JsonResponse({'success': True})
    notice = notices.filter(is_read=False).order_by('created_at', 'pk').first()
    response = JsonResponse({'notification': {'id': notice.pk, 'title': notice.title,
        'message': notice.message, 'link': notice.link} if notice else None})
    response['Cache-Control'] = 'private, no-store'
    return response


class DeleteShopForm(DeleteForm):
    confirmation = forms.CharField(label='Type DELETE to permanently remove this shop from the hunt')


@game.manager_only
@require_http_methods(['GET', 'POST'])
def delete_shop(request, pk, stop_id):
    hunt = get_object_or_404(Hunt, pk=pk)
    stop = get_object_or_404(Stop, pk=stop_id, hunt=hunt)
    form = DeleteShopForm(request.POST if request.method == 'POST' else None)
    if request.method == 'POST' and form.is_valid():
        with transaction.atomic():
            hunt = get_object_or_404(Hunt.objects.select_for_update(), pk=pk)
            stop = get_object_or_404(Stop.objects.select_for_update(), pk=stop_id, hunt=hunt)
            first_id = hunt.stops.order_by('position').values_list('pk', flat=True).first()
            audit(request, hunt, 'hunt_shop_delete', {'stop': stop.pk, 'shop_name': stop.display_shop_name,
                'visits_deleted': Visit.objects.filter(stop=stop).count()})
            submissions = ShopSubmission.objects.filter(hunt=hunt, approved_stop=stop)
            links = [reverse('treasure_hunt:owner_qr', args=[sid]) for sid in submissions.values_list('pk', flat=True)]
            links += [reverse('treasure_hunt:review_submission', args=[sid]) for sid in submissions.values_list('pk', flat=True)]
            UserNotification.objects.filter(title__in=['Treasure Hunt shop approved', 'Treasure Hunt shop awaiting approval'], link__in=links).delete()
            submissions.delete()
            Visit.objects.filter(stop=stop).delete()
            stop.delete()
            hunt.active = False
            if first_id == stop_id:
                first = hunt.stops.order_by('position').first()
                hunt.first_clue = first.clue if first else ''
            hunt.save(update_fields=['active', 'first_clue'])
            from .services import next_stop
            for entry in hunt.participations.select_for_update():
                entry.selected_stop = next_stop(entry)
                entry.completed_at = ((entry.completed_at or timezone.now())
                    if entry.selected_stop is None and hunt.stops.exists() else None)
                entry.save(update_fields=['selected_stop', 'completed_at'])
        messages.success(request, 'Shop removed from this hunt, including its questions, visits and points. The hunt is paused; review the route before resuming.')
        return redirect('treasure_hunt:manage_hunt', pk=pk)
    return render(request, 'treasure_hunt/delete_shop.html', {'hunt': hunt, 'stop': stop, 'form': form,
        'visit_count': Visit.objects.filter(stop=stop).count()}, status=400 if request.method == 'POST' else 200)
