from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from jobs.models import User, CompanyProfile, Flick, UserNotification
from .models import Hunt, Stop, Question, Participation, Visit, PointEvent, ShopSubmission
from .services import points_summary
from .views import current_stop


class HuntWorkflowTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = User.objects.create_user('workflow-admin', admin_role='super_admin')
        cls.staff = User.objects.create_user('workflow-staff', is_staff=True)
        cls.a = User.objects.create_user('workflow-player-a', pincode='600073')
        cls.b = User.objects.create_user('workflow-player-b', pincode='600073')
        cls.owners = []
        cls.shops = []
        cls.hunt = Hunt.objects.create(title='Three shop trail', pincode='600073', first_clue='ADMIN FIRST CLUE')
        cls.draft = Hunt.objects.create(title='Owner submissions', pincode='600073', first_clue='ADMIN OWNER CLUE')
        for i in range(1, 4):
            owner = User.objects.create_user(f'workflow-owner-{i}', user_type='shop', pincode='600073')
            shop = CompanyProfile.objects.create(user=owner, company_name=f'Workflow Shop {i}')
            cls.owners.append(owner); cls.shops.append(shop)
            stop = Stop.objects.create(hunt=cls.hunt, shop=shop, position=i, clue=f'OWNER CLUE {i}')
            Question.objects.create(stop=stop, position=1, text=f'Shop {i} question?',
                option_a='Yes', option_b='No', option_c='Maybe', option_d='Never', correct_option='A')

    def url(self, name, *args):
        return reverse('treasure_hunt:' + name, args=args)

    def login(self, user):
        self.client.force_login(user)

    def admin_start(self, hunt=None):
        hunt = hunt or self.hunt
        self.login(self.admin)
        self.assertEqual(self.client.post(self.url('manage_hunt', hunt.pk), {'action': 'start'}).status_code, 302)
        hunt.refresh_from_db()
        return hunt

    def join(self, user):
        self.login(user)
        self.assertEqual(self.client.post(self.url('start', self.hunt.pk)).status_code, 302)
        return Participation.objects.get(hunt=self.hunt, user=user)

    def complete(self, entry, stop):
        self.login(entry.user)
        self.assertEqual(self.client.post(self.url('check_in', stop.qr_token)).status_code, 302)
        self.assertEqual(self.client.post(self.url('questions', entry.hunt_id),
            {f'q_{stop.questions.get().pk}': 'A'}).status_code, 302)
        visit = Visit.objects.get(participation=entry, stop=stop)
        response = self.client.post('/flicks/post/', {'hunt_visit': str(visit.pk), 'caption': 'My shop visit'},
                                    HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertTrue(response.json()['success'], response.content)
        entry.refresh_from_db()

    def proposal(self, owner=None, clue='OWNER SUBMITTED CLUE'):
        self.login(owner or self.owners[0])
        payload = {'hunt': self.draft.pk, 'clue': clue, 'questions-TOTAL_FORMS': 5, 'questions-INITIAL_FORMS': 0}
        for key, value in {'text': 'Submitted question?', 'option_a': 'First', 'option_b': 'Second',
                           'option_c': 'Third', 'option_d': 'Fourth', 'correct_option': 'B'}.items():
            payload['questions-0-' + key] = value
        return payload

    def submit(self, owner=None):
        payload = self.proposal(owner)
        self.assertEqual(self.client.post(self.url('owner_submit'), payload).status_code, 302)
        return ShopSubmission.objects.get(hunt=self.draft, shop__user=owner or self.owners[0])

    def decision(self, submission, decision='approve', position=1, note=''):
        self.login(self.admin)
        review = self.client.get(self.url('review_submission', submission.pk))
        token = review.context['form'].initial['review_token']
        return self.client.post(self.url('review_submission', submission.pk), {
            'review_token': token, 'decision': decision, 'position': position, 'note': note})

    def test_owner_proposal_is_private_until_admin_approves_and_positions_it(self):
        submission = self.submit()
        self.assertEqual(submission.status, 'pending')
        self.assertFalse(self.draft.stops.exists())
        self.login(self.owners[1])
        self.assertNotContains(self.client.get(self.url('owner_submit')), 'OWNER SUBMITTED CLUE')
        self.assertEqual(self.client.get(self.url('review_submission', submission.pk)).status_code, 403)
        self.assertEqual(self.decision(submission, position=3).status_code, 302)
        submission.refresh_from_db()
        self.assertEqual(submission.status, 'approved')
        stop = self.draft.stops.get()
        self.assertEqual((stop.position, stop.shop_id, stop.clue), (3, self.shops[0].pk, submission.clue))
        self.assertEqual(stop.questions.get().correct_option, 'B')
        self.assertEqual(submission.reviewed_by_id, self.admin.pk)
        changed = self.proposal(clue='Not approved edit')
        self.assertEqual(self.client.post(self.url('owner_submit'), changed).status_code, 200)
        stop.refresh_from_db(); self.assertEqual(stop.clue, 'OWNER SUBMITTED CLUE')

    def test_shop_approval_notice_is_owner_only_persistent_and_dismissed_once(self):
        submission = self.submit()
        self.login(self.owners[0])
        self.assertIsNone(self.client.get(self.url('approval_notice')).json()['notification'])
        self.decision(submission)
        notice = UserNotification.objects.get(user=self.owners[0], title='Treasure Hunt shop approved')
        self.login(self.owners[1])
        self.assertIsNone(self.client.get(self.url('approval_notice')).json()['notification'])
        self.assertEqual(self.client.post(self.url('approval_notice'), {'notification': notice.pk}).status_code, 404)
        self.login(self.owners[0])
        data = self.client.get(self.url('approval_notice')).json()['notification']
        self.assertEqual(data['id'], notice.pk)
        self.assertEqual(data['link'], self.url('owner_qr', submission.pk))
        self.assertIn(submission.shop_name, data['message'])
        self.client.get(self.url('approval_notice')); notice.refresh_from_db()
        self.assertFalse(notice.is_read)
        secure = Client(enforce_csrf_checks=True); secure.force_login(self.owners[0])
        self.assertEqual(secure.post(self.url('approval_notice'), {'notification': notice.pk}).status_code, 403)
        self.assertEqual(self.client.post(self.url('approval_notice'), {'notification': notice.pk}).status_code, 200)
        notice.refresh_from_db(); self.assertTrue(notice.is_read)
        self.assertIsNone(self.client.get(self.url('approval_notice')).json()['notification'])

    def test_rejection_requires_feedback_and_owner_can_resubmit(self):
        submission = self.submit()
        self.assertEqual(self.decision(submission, 'reject').status_code, 200)
        submission.refresh_from_db(); self.assertEqual(submission.status, 'pending')
        self.assertEqual(self.decision(submission, 'reject', note='Please improve the clue.').status_code, 302)
        submission.refresh_from_db(); self.assertEqual(submission.status, 'rejected')
        payload = self.proposal(clue='Corrected owner clue')
        self.assertEqual(self.client.post(self.url('owner_submit'), payload).status_code, 302)
        submission.refresh_from_db()
        self.assertEqual((submission.status, submission.clue), ('pending', 'Corrected owner clue'))
        self.assertFalse(self.draft.stops.exists())

    def test_stale_review_cannot_approve_unseen_owner_changes(self):
        submission = self.submit()
        self.login(self.admin)
        token = self.client.get(self.url('review_submission', submission.pk)).context['form'].initial['review_token']
        self.decision(submission, 'reject', note='Fix this clue first.')
        self.client.post(self.url('owner_submit'), self.proposal(clue='New revision'))
        self.login(self.admin)
        response = self.client.post(self.url('review_submission', submission.pk),
            {'review_token': token, 'decision': 'approve', 'position': 1})
        self.assertEqual(response.status_code, 409)
        self.assertFalse(self.draft.stops.exists())

    def test_duplicate_position_rejected_and_approval_is_not_repeated(self):
        Stop.objects.create(hunt=self.draft, shop=self.shops[1], position=1, clue='Existing')
        submission = self.submit()
        self.assertEqual(self.decision(submission, position=1).status_code, 200)
        self.assertEqual(self.draft.stops.count(), 1)
        self.assertEqual(self.decision(submission, position=4).status_code, 302)
        self.assertEqual(self.draft.stops.count(), 2)
        self.assertEqual(self.decision(submission, position=5).status_code, 409)
        self.assertEqual(self.draft.stops.count(), 2)

    def test_two_users_three_shops_change_clue_and_return_to_skipped_shop(self):
        self.admin_start()
        a = self.join(self.a)
        self.assertContains(self.client.get(self.url('progress', self.hunt.pk)), 'ADMIN FIRST CLUE')
        b = self.join(self.b)
        self.client.post(self.url('change_clue', self.hunt.pk))
        b.refresh_from_db(); a.refresh_from_db()
        self.assertEqual(current_stop(a).position, 1)
        self.assertEqual(current_stop(b).position, 2)
        self.assertEqual(points_summary(b)['earned_points'], 0)
        self.assertFalse(b.visits.exists())
        self.assertContains(self.client.get(self.url('progress', self.hunt.pk)), 'OWNER CLUE 2')
        self.complete(b, current_stop(b))
        self.assertEqual(current_stop(b).position, 3)
        self.complete(b, current_stop(b))
        self.assertEqual(current_stop(b).position, 1)
        self.assertIsNone(b.completed_at)
        self.complete(b, current_stop(b))
        self.assertIsNotNone(b.completed_at)
        self.assertEqual(b.visits.filter(completed_at__isnull=False).count(), 3)
        self.assertEqual(points_summary(b)['earned_points'], 60)
        a.refresh_from_db(); self.assertEqual(current_stop(a).position, 1)
        self.assertEqual(points_summary(a)['earned_points'], 0)

    def test_change_clue_is_post_only_and_cannot_abandon_a_scanned_step(self):
        self.admin_start(); entry = self.join(self.a)
        self.assertEqual(self.client.get(self.url('change_clue', self.hunt.pk)).status_code, 405)
        stop = current_stop(entry)
        self.client.post(self.url('check_in', stop.qr_token))
        self.assertEqual(self.client.post(self.url('change_clue', self.hunt.pk)).status_code, 400)
        entry.refresh_from_db(); self.assertEqual(current_stop(entry).pk, stop.pk)
        self.assertEqual(points_summary(entry)['earned_points'], 10)
        secure = Client(enforce_csrf_checks=True); secure.force_login(self.a)
        self.assertEqual(secure.post(self.url('change_clue', self.hunt.pk)).status_code, 403)

    def test_qr_cannot_bypass_explicit_start_and_first_clue(self):
        self.admin_start(); self.login(self.a)
        stop = self.hunt.stops.first()
        for method in ['get', 'post']:
            response = getattr(self.client, method)(self.url('check_in', stop.qr_token))
            self.assertRedirects(response, self.url('detail', self.hunt.pk))
        self.assertFalse(Participation.objects.exists())
        self.assertFalse(PointEvent.objects.exists())
        self.join(self.a)
        self.assertContains(self.client.get(self.url('progress', self.hunt.pk)), 'ADMIN FIRST CLUE')

    def test_start_sets_sixty_days_and_pause_resume_never_resets_deadline(self):
        hunt = self.admin_start()
        self.assertEqual(hunt.closes_at - hunt.starts_at, timedelta(days=60))
        dates = (hunt.starts_at, hunt.closes_at)
        self.client.post(self.url('manage_hunt', hunt.pk), {'action': 'pause'})
        self.client.post(self.url('manage_hunt', hunt.pk), {'action': 'start'})
        hunt.refresh_from_db(); self.assertEqual((hunt.starts_at, hunt.closes_at), dates)

    def test_exact_deadline_blocks_every_gameplay_endpoint_and_retains_points(self):
        hunt = self.admin_start(); entry = self.join(self.a); stop = current_stop(entry)
        self.client.post(self.url('check_in', stop.qr_token))
        self.client.post(self.url('questions', hunt.pk), {f'q_{stop.questions.get().pk}': 'A'})
        visit = entry.visits.get()
        frozen = SimpleNamespace(now=lambda: hunt.closes_at)
        before = list(PointEvent.objects.values_list('pk', 'amount'))
        with patch('treasure_hunt.models.timezone', frozen), patch('treasure_hunt.services.timezone', frozen):
            for name, args, payload in [
                ('start', [hunt.pk], {}), ('check_in', [stop.qr_token], {}),
                ('questions', [hunt.pk], {}), ('skip_selfie', [hunt.pk], {}), ('change_clue', [hunt.pk], {})]:
                self.assertEqual(self.client.post(self.url(name, *args), payload).status_code, 403, name)
            self.assertEqual(self.client.post('/flicks/post/', {'hunt_visit': str(visit.pk), 'caption': 'Too late'},
                HTTP_X_REQUESTED_WITH='XMLHttpRequest').status_code, 403)
            self.assertEqual(self.client.get(self.url('detail', hunt.pk)).status_code, 404)
            self.assertContains(self.client.get(self.url('progress', hunt.pk)), 'This hunt is closed.')
            self.assertNotContains(self.client.get(self.url('progress', hunt.pk)), 'ADMIN FIRST CLUE')
        self.assertEqual(list(PointEvent.objects.values_list('pk', 'amount')), before)
        self.assertFalse(Flick.objects.exists())

    def test_scheduled_hunt_is_not_playable_early_and_expired_start_cannot_reopen(self):
        future = timezone.now() + timedelta(days=2)
        self.hunt.starts_at = future; self.hunt.save()
        self.admin_start()
        self.login(self.a)
        self.assertEqual(self.client.post(self.url('start', self.hunt.pk)).status_code, 403)
        self.login(self.admin)
        self.hunt.closes_at = timezone.now() - timedelta(seconds=1)
        self.hunt.save(update_fields=['closes_at'])
        deadline = self.hunt.closes_at
        self.client.post(self.url('manage_hunt', self.hunt.pk), {'action': 'start'})
        self.hunt.refresh_from_db(); self.assertEqual(self.hunt.closes_at, deadline)
        self.assertFalse(self.hunt.is_open)

    def test_delete_is_super_admin_only_csrf_protected_and_permanent(self):
        self.admin_start(); entry = self.join(self.a); self.complete(entry, current_stop(entry))
        hunt_id = self.hunt.pk
        token = self.hunt.stops.last().qr_token
        flick_id = entry.visits.get().flick_id
        self.login(self.staff)
        self.assertEqual(self.client.post(self.url('delete', self.hunt.pk), {'confirmation': 'DELETE'}).status_code, 403)
        secure = Client(enforce_csrf_checks=True); secure.force_login(self.admin)
        self.assertEqual(secure.post(self.url('delete', self.hunt.pk), {'confirmation': 'DELETE'}).status_code, 403)
        self.login(self.admin)
        self.assertEqual(self.client.post(self.url('delete', self.hunt.pk), {'confirmation': 'no'}).status_code, 400)
        self.assertEqual(self.client.post(self.url('delete', self.hunt.pk), {'confirmation': 'DELETE'}).status_code, 302)
        self.assertFalse(Hunt.objects.filter(pk=hunt_id).exists())
        self.assertFalse(Participation.objects.filter(hunt_id=hunt_id).exists())
        self.assertFalse(Visit.objects.exists())
        self.assertFalse(PointEvent.objects.exists())
        self.assertFalse(Stop.objects.filter(hunt_id=hunt_id).exists())
        self.assertFalse(Question.objects.filter(stop__hunt_id=hunt_id).exists())
        self.assertTrue(Flick.objects.filter(pk=flick_id).exists())
        self.assertTrue(CompanyProfile.objects.filter(pk=self.shops[0].pk).exists())
        self.assertTrue(Hunt.objects.filter(pk=self.draft.pk).exists())
        self.login(self.a)
        self.assertEqual(self.client.get(self.url('progress', hunt_id)).status_code, 404)
        self.assertEqual(self.client.post(self.url('check_in', token)).status_code, 404)

    def test_archived_hunt_can_be_permanently_deleted_with_its_submissions(self):
        submission = self.submit()
        self.decision(submission)
        self.draft.deleted_at = timezone.now()
        self.draft.save(update_fields=['deleted_at'])
        self.login(self.admin)
        self.assertContains(self.client.get(self.url('manage_hunt', self.draft.pk)), 'Permanently delete hunt')
        self.assertEqual(self.client.post(self.url('delete', self.draft.pk), {'confirmation': 'DELETE'}).status_code, 302)
        self.assertFalse(Hunt.objects.filter(pk=self.draft.pk).exists())
        self.assertFalse(ShopSubmission.objects.filter(pk=submission.pk).exists())

    def test_delete_shop_reassigns_players_and_only_removes_its_points(self):
        self.admin_start(); a = self.join(self.a); b = self.join(self.b)
        first = self.hunt.stops.get(position=1); first_id = first.pk; token = first.qr_token
        self.complete(a, first); flick_id = a.visits.get(stop=first).flick_id
        second = self.hunt.stops.get(position=2)
        self.login(self.a); self.client.post(self.url('check_in', second.qr_token))
        self.login(self.b); self.client.post(self.url('check_in', first.qr_token))
        self.login(self.admin)
        response = self.client.post(self.url('delete_shop', self.hunt.pk, first_id), {'confirmation': 'DELETE'})
        self.assertEqual(response.status_code, 302)
        self.hunt.refresh_from_db(); a.refresh_from_db(); b.refresh_from_db()
        self.assertFalse(self.hunt.active)
        self.assertFalse(Stop.objects.filter(pk=first_id).exists())
        self.assertFalse(Visit.objects.filter(stop_id=first_id).exists())
        self.assertEqual(points_summary(a)['earned_points'], 10)
        self.assertEqual(points_summary(b)['earned_points'], 0)
        self.assertEqual((a.selected_stop_id, b.selected_stop_id), (second.pk, second.pk))
        self.assertEqual(self.hunt.first_clue, second.clue)
        self.assertTrue(Flick.objects.filter(pk=flick_id).exists())
        self.assertTrue(CompanyProfile.objects.filter(pk=self.shops[0].pk).exists())
        self.login(self.a)
        self.assertEqual(self.client.post(self.url('check_in', token)).status_code, 404)

    def test_delete_shop_requires_super_admin_csrf_confirmation_and_matching_hunt(self):
        stop = self.hunt.stops.first(); url = self.url('delete_shop', self.hunt.pk, stop.pk)
        self.login(self.staff); self.assertEqual(self.client.post(url, {'confirmation': 'DELETE'}).status_code, 403)
        secure = Client(enforce_csrf_checks=True); secure.force_login(self.admin)
        self.assertEqual(secure.post(url, {'confirmation': 'DELETE'}).status_code, 403)
        self.login(self.admin)
        self.assertEqual(self.client.get(url).status_code, 200)
        self.assertEqual(self.client.post(url, {'confirmation': 'no'}).status_code, 400)
        self.assertEqual(self.client.post(self.url('delete_shop', self.draft.pk, stop.pk), {'confirmation': 'DELETE'}).status_code, 404)
        self.assertTrue(Stop.objects.filter(pk=stop.pk).exists())

    def test_delete_approved_only_shop_cleans_submission_and_notification(self):
        submission = self.submit(); self.decision(submission); submission.refresh_from_db()
        stop_id = submission.approved_stop_id
        self.login(self.admin)
        self.assertEqual(self.client.post(self.url('delete_shop', self.draft.pk, stop_id), {'confirmation': 'DELETE'}).status_code, 302)
        self.assertFalse(ShopSubmission.objects.filter(pk=submission.pk).exists())
        self.assertFalse(UserNotification.objects.filter(title='Treasure Hunt shop approved').exists())
        self.draft.refresh_from_db()
        self.assertFalse(self.draft.active); self.assertEqual(self.draft.first_clue, '')
        self.assertTrue(CompanyProfile.objects.filter(pk=self.shops[0].pk).exists())

    def test_owner_cannot_submit_as_another_business_and_nonowners_cannot_submit(self):
        self.login(self.a)
        self.assertEqual(self.client.get(self.url('owner_submit')).status_code, 403)
        payload = self.proposal(self.owners[0]); payload['shop'] = self.shops[1].pk
        self.assertEqual(self.client.post(self.url('owner_submit'), payload).status_code, 302)
        self.assertEqual(ShopSubmission.objects.get().shop_id, self.shops[0].pk)

    def test_owner_qr_is_available_only_after_approval_and_only_to_its_owner(self):
        submission = self.submit()
        self.assertEqual(self.client.get(self.url('owner_qr', submission.pk)).status_code, 404)
        self.decision(submission)
        self.login(self.owners[0])
        response = self.client.get(self.url('owner_qr', submission.pk), {'format': 'image'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'image/png')
        self.assertTrue(response.content.startswith(b'\x89PNG'))
        self.assertEqual(response['Cache-Control'], 'private, no-store')
        self.login(self.owners[1])
        self.assertEqual(self.client.get(self.url('owner_qr', submission.pk)).status_code, 404)

    def test_manual_close_keeps_pending_flick_review_and_earned_scores(self):
        from jobs.flick_moderation import review_flick
        self.admin_start(); entry = self.join(self.a); self.complete(entry, current_stop(entry))
        flick = entry.visits.get().flick
        self.login(self.admin)
        self.client.post(self.url('manage_hunt', self.hunt.pk), {'action': 'close'})
        self.hunt.refresh_from_db(); self.assertTrue(self.hunt.is_closed)
        review_flick(self.admin, flick.pk, 'approved', reviewed=True)
        self.assertEqual(points_summary(entry)['earned_points'], 30)

    def test_routes_cannot_change_after_participant_start(self):
        submission = self.submit()
        self.assertEqual(self.decision(submission).status_code, 302)
        self.admin_start(self.draft)
        self.login(self.a); self.client.post(self.url('start', self.draft.pk))
        self.login(self.admin); self.client.post(self.url('manage_hunt', self.draft.pk), {'action': 'pause'})
        second = ShopSubmission.objects.create(hunt=self.draft, shop=self.shops[1], shop_name='Second',
            submitted_by=self.owners[1], clue='Another clue', questions=submission.questions)
        self.assertEqual(self.decision(second, position=2).status_code, 200)
        self.assertEqual(self.draft.stops.count(), 1)


    def test_play_shows_coming_soon_until_approved_route_is_started(self):
        self.login(self.a)
        response = self.client.get(self.url('play'))
        self.assertContains(response, 'Coming soon')
        self.assertNotContains(response, 'ADMIN FIRST CLUE')
        self.admin_start(); self.login(self.a)
        response = self.client.get(self.url('play'))
        self.assertContains(response, 'ADMIN FIRST CLUE')
        self.assertNotContains(response, 'OWNER CLUE 2')
        self.assertFalse(Participation.objects.filter(user=self.a).exists())
        response = self.client.post(self.url('play'), {'hunt': self.hunt.pk})
        self.assertRedirects(response, self.url('progress', self.hunt.pk))
        self.assertRedirects(self.client.get(self.url('play')), self.url('progress', self.hunt.pk))

    def test_play_does_not_expose_clues_to_guests_or_closed_hunts(self):
        self.admin_start(); self.client.logout()
        self.assertEqual(self.client.get(self.url('play')).status_code, 302)
        self.hunt.active = False; self.hunt.save(update_fields=['active'])
        self.login(self.a)
        self.assertContains(self.client.get(self.url('play')), 'Coming soon')
        self.assertEqual(self.client.post(self.url('play'), {'hunt': 'invalid'}).status_code, 400)
        self.assertEqual(self.client.post(self.url('play'), {'hunt': self.hunt.pk}).status_code, 403)
        self.assertFalse(Participation.objects.filter(user=self.a).exists())


    def test_owner_submission_notifies_active_super_admins_and_is_pending_first(self):
        root = User.objects.create_superuser('notification-root', password='TestPass123')
        inactive = User.objects.create_user('inactive-admin', admin_role='super_admin', is_active=False)
        old = self.submit(); self.decision(old)
        new = self.submit(self.owners[1])
        notices = UserNotification.objects.filter(title='Treasure Hunt shop awaiting approval', link=self.url('review_submission', new.pk))
        self.assertEqual(set(notices.values_list('user_id', flat=True)), {self.admin.pk, root.pk})
        self.assertFalse(notices.filter(user__in=[self.staff, inactive]).exists())
        count = notices.count()
        self.client.post(self.url('owner_submit'), self.proposal(self.owners[1]))
        self.assertEqual(notices.count(), count)
        self.login(self.admin)
        page = self.client.get(self.url('submissions'))
        self.assertEqual(page.context['submissions'].first().pk, new.pk)
        self.assertContains(page, '1 pending approval')
        self.assertContains(page, new.shop_name)
        self.decision(new, position=2)
        self.assertFalse(notices.filter(is_read=False).exists())

    def test_owner_can_send_proposal_to_started_hunt_without_changing_route_or_points(self):
        self.admin_start(); entry = self.join(self.a)
        owner = User.objects.create_user('late-shop-owner', user_type='shop', pincode='600073')
        shop = CompanyProfile.objects.create(user=owner, company_name='Late Shop')
        payload = self.proposal(owner); payload['hunt'] = self.hunt.pk
        before = list(self.hunt.stops.values_list('pk', 'position'))
        self.assertEqual(self.client.post(self.url('owner_submit'), payload).status_code, 302)
        submission = ShopSubmission.objects.get(shop=shop, hunt=self.hunt)
        self.assertEqual(submission.status, 'pending')
        self.assertEqual(list(self.hunt.stops.values_list('pk', 'position')), before)
        self.assertEqual(points_summary(entry)['earned_points'], 0)
        self.login(self.admin)
        self.assertContains(self.client.get(self.url('submissions')), 'Late Shop')
        self.client.post(self.url('manage_hunt', self.hunt.pk), {'action': 'close'})
        self.login(owner)
        self.assertFalse(self.client.get(self.url('owner_submit')).context['form'].fields['hunt'].queryset.filter(pk=self.hunt.pk).exists())


    def test_business_dashboard_shows_own_hunt_application_and_approval_message(self):
        submission = self.submit()
        other = self.submit(self.owners[1])
        self.login(self.owners[0])
        response = self.client.get('/employer/dashboard/')
        self.assertContains(response, 'data-sec="treasure-hunt"')
        self.assertContains(response, 'Set clue &amp; questions / Apply')
        self.assertContains(response, 'Waiting for Super Admin approval.')
        self.assertEqual([item.pk for item in response.context['hunt_submissions']], [submission.pk])
        self.decision(submission)
        self.login(self.owners[0])
        response = self.client.get('/employer/dashboard/')
        self.assertContains(response, 'Super Admin approved your shop.')
        self.assertContains(response, 'data-hunt-approval')
        self.assertContains(response, self.url('owner_qr', submission.pk))
        self.assertNotContains(response, self.url('owner_qr', other.pk))

    def test_coming_soon_has_navigation_and_business_registration_action(self):
        self.login(self.a)
        response = self.client.get(self.url('play'))
        self.assertContains(response, 'Coming soon')
        self.assertContains(response, 'Register Your Business')
        self.assertContains(response, self.url('register_shop'))
        self.assertContains(response, 'class="th-game-nav"')
        for label in ['Home', 'Points', 'Flick', 'Explore']:
            self.assertContains(response, '<span>' + label + '</span>')
