import io
import shutil
import uuid
from pathlib import Path
from datetime import timedelta
from unittest.mock import patch

from PIL import Image
from django.core.files.uploadedfile import SimpleUploadedFile
from django.conf import settings
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from jobs.models import User, CompanyProfile
from .models import Hunt, Stop, Question, Participation, Visit, PointEvent
from .services import points_summary


@override_settings(ALLOWED_HOSTS=['testserver'], SECURE_SSL_REDIRECT=False,
                   PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class TreasureHuntTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.player = User.objects.create_user('hunter', password='local-test', pincode='600073')
        cls.other = User.objects.create_user('other-hunter', pincode='600073')
        cls.admin = User.objects.create_user('hunt-manager', admin_role='super_admin', pincode='600073')
        cls.staff = User.objects.create_user('staff-only', is_staff=True, pincode='600073')
        cls.hunt = Hunt.objects.create(title='Neighbourhood Trail', pincode='600073')
        cls.stops = []
        for position in (1, 2):
            owner = User.objects.create_user(f'shop-{position}', user_type='shop', pincode='600073')
            shop = CompanyProfile.objects.create(user=owner, company_name=f'Shop {position}')
            stop = Stop.objects.create(hunt=cls.hunt, shop=shop, position=position, clue=f'PRIVATE CLUE {position}: find the shop.')
            for number in range(1, 6):
                Question.objects.create(stop=stop, position=number, text=f'Question {number}?', option_a='First', option_b='Second', option_c='Third', option_d='Fourth', correct_option='B')
            cls.stops.append(stop)
        cls.hunt.active = True
        cls.hunt.save()

    def setUp(self):
        self.file_dir = Path(settings.BASE_DIR) / ".test-tmp" / ("hunt-" + uuid.uuid4().hex)
        self.file_dir.mkdir(parents=True)
        self.settings_override = override_settings(TREASURE_HUNT_PRIVATE_ROOT=str(self.file_dir))
        self.settings_override.enable()
        self.addCleanup(self.settings_override.disable)
        self.addCleanup(self.clean_files)
        self.client.force_login(self.player)

    def clean_files(self):
        assert self.file_dir.resolve().is_relative_to((Path(settings.BASE_DIR) / ".test-tmp").resolve())
        shutil.rmtree(self.file_dir)

    def url(self, name, *args):
        return reverse('treasure_hunt:' + name, args=args)

    def start_hunt(self):
        response = self.client.post(self.url('start', self.hunt.pk))
        self.assertEqual(response.status_code, 302)
        return Participation.objects.get(user=self.player, hunt=self.hunt)

    def scan_shop(self, stop):
        return self.client.post(self.url('check_in', stop.qr_token))

    def answers(self, stop, answer='B'):
        return {f'q_{q.pk}': answer for q in stop.questions.all()}

    def photo(self, metadata=False):
        output = io.BytesIO()
        image = Image.new('RGB', (80, 80), 'green')
        exif = Image.Exif()
        if metadata:
            exif[270] = 'Private camera metadata'
        image.save(output, 'JPEG', exif=exif)
        return SimpleUploadedFile('shop-selfie.jpg', output.getvalue(), content_type='image/jpeg')

    def complete_stop(self, stop):
        self.assertEqual(self.scan_shop(stop).status_code, 302)
        response = self.client.post(self.url('questions', self.hunt.pk), self.answers(stop))
        self.assertRedirects(response, '/flicks/post/?hunt_visit=' + str(Visit.objects.get(stop=stop, participation__user=self.player).pk), fetch_redirect_response=False)
        response = self.client.post(self.url('selfie', self.hunt.pk), {'selfie': self.photo(), 'consent': 'on'})
        self.assertEqual(response.status_code, 302)

    def test_public_hunt_does_not_reveal_future_clues_or_answers(self):
        self.client.logout()
        response = self.client.get(self.url('detail', self.hunt.pk))
        self.assertContains(response, 'Sign in to start')
        self.assertNotContains(response, 'PRIVATE CLUE')
        self.assertNotContains(response, str(self.stops[1].qr_token))
        self.assertEqual(Participation.objects.count(), 0)

    def test_start_is_authenticated_post_and_idempotent(self):
        self.assertEqual(self.client.get(self.url('start', self.hunt.pk)).status_code, 405)
        entry = self.start_hunt()
        self.start_hunt()
        self.assertEqual(Participation.objects.count(), 1)
        self.assertIsNone(entry.completed_at)
        self.client.logout()
        self.assertEqual(self.client.post(self.url('start', self.hunt.pk)).status_code, 302)

    def test_current_clue_only_and_direct_questions_require_qr(self):
        self.start_hunt()
        response = self.client.get(self.url('progress', self.hunt.pk))
        self.assertContains(response, 'PRIVATE CLUE 1')
        self.assertNotContains(response, 'PRIVATE CLUE 2')
        self.assertNotContains(response, str(self.stops[0].qr_token))
        self.assertEqual(self.client.get(self.url('questions', self.hunt.pk)).status_code, 404)
        self.assertEqual(self.client.post(self.url('questions', self.hunt.pk), self.answers(self.stops[0])).status_code, 404)
        self.assertEqual(self.client.post(self.url('selfie', self.hunt.pk), {'selfie': self.photo(), 'consent': 'on'}).status_code, 404)

    def test_future_qr_is_rejected_and_get_does_not_check_in(self):
        self.start_hunt()
        self.assertEqual(self.client.get(self.url('check_in', self.stops[1].qr_token)).status_code, 403)
        self.assertEqual(self.scan_shop(self.stops[1]).status_code, 403)
        self.assertEqual(self.client.get(self.url('check_in', self.stops[0].qr_token)).status_code, 200)
        self.assertEqual(Visit.objects.count(), 0)
        self.scan_shop(self.stops[0])
        self.scan_shop(self.stops[0])
        self.assertEqual(Visit.objects.count(), 1)

    def test_one_question_is_persisted_and_other_question_answers_cannot_replace_it(self):
        entry = self.start_hunt(); self.scan_shop(self.stops[0])
        response = self.client.get(self.url('questions', self.hunt.pk))
        self.assertEqual(len(response.context['form'].fields), 1)
        visit = Visit.objects.get(participation=entry, stop=self.stops[0])
        assigned = visit.assigned_question
        self.assertIsNotNone(assigned)
        for question in self.stops[0].questions.exclude(pk=assigned.pk):
            self.assertNotIn(f'q_{question.pk}', response.context['form'].fields)
        with patch('treasure_hunt.views.choose_question') as choose:
            response = self.client.get(self.url('questions', self.hunt.pk))
            choose.assert_not_called()
        self.assertEqual(list(response.context['form'].fields), [f'q_{assigned.pk}'])
        other = self.stops[0].questions.exclude(pk=assigned.pk).first()
        response = self.client.post(self.url('questions', self.hunt.pk), {f'q_{other.pk}': 'B'})
        self.assertEqual(response.status_code, 200)
        visit.refresh_from_db(); self.assertFalse(visit.quiz_finished)
        response = self.client.post(self.url('questions', self.hunt.pk), {f'q_{assigned.pk}': 'B'})
        self.assertEqual(response.status_code, 302)
        visit.refresh_from_db(); self.assertIsNotNone(visit.quiz_passed_at)
        self.assertEqual(points_summary(entry)['earned_points'], 20)

    def test_correct_answer_message_on_flick_page_uses_success_style(self):
        entry = self.start_hunt(); self.scan_shop(self.stops[0])
        self.client.post(self.url('questions', self.hunt.pk), self.answers(self.stops[0]))
        visit = Visit.objects.get(participation=entry, stop=self.stops[0])
        response = self.client.get('/flicks/post/?hunt_visit=' + str(visit.pk))
        self.assertContains(response, 'flick-message flick-message-success')
        self.assertContains(response, 'Correct answer: +10 points.')
        self.assertContains(response, 'Upload Flick &amp; see next clue')
        self.assertNotContains(response, 'flick-message flick-message-error')

    def test_successive_players_receive_different_random_questions_from_the_pool(self):
        assigned_ids = []
        for number in range(6):
            player = User.objects.create_user(f'random-player-{number}', pincode='600073')
            self.client.force_login(player)
            self.client.post(self.url('start', self.hunt.pk))
            self.scan_shop(self.stops[0])
            response = self.client.get(self.url('questions', self.hunt.pk))
            self.assertEqual(len(response.context['form'].fields), 1)
            visit = Visit.objects.get(participation__user=player, stop=self.stops[0])
            assigned_ids.append(visit.assigned_question_id)
        self.assertEqual(len(set(assigned_ids[:5])), 5)
        self.assertIn(assigned_ids[5], assigned_ids[:5])

    def test_wrong_submission_deducts_five_once_and_unlocks_flick(self):
        entry = self.start_hunt(); self.scan_shop(self.stops[0])
        self.client.get(self.url('questions', self.hunt.pk))
        visit = Visit.objects.get(participation=entry, stop=self.stops[0])
        partial = self.answers(self.stops[0]); partial.pop(f'q_{visit.assigned_question_id}')
        self.assertEqual(self.client.post(self.url('questions', self.hunt.pk), partial).status_code, 200)
        self.assertEqual(PointEvent.objects.count(), 1)
        response = self.client.post(self.url('questions', self.hunt.pk), self.answers(self.stops[0], 'A'))
        visit = Visit.objects.get()
        endpoint = '/flicks/post/?hunt_visit=' + str(visit.pk)
        self.assertRedirects(response, endpoint)
        self.assertIsNotNone(visit.quiz_submitted_at)
        self.assertIsNone(visit.quiz_passed_at)
        self.assertEqual(points_summary(entry)['earned_points'], 5)
        self.assertEqual(PointEvent.objects.get(kind='wrong').amount, -5)
        for answer in ['A', 'B', 'A']:
            self.assertRedirects(self.client.post(self.url('questions', self.hunt.pk), self.answers(self.stops[0], answer)), endpoint)
        self.assertEqual(PointEvent.objects.filter(kind='wrong').count(), 1)
        self.assertFalse(PointEvent.objects.filter(kind='quiz').exists())
        self.assertEqual(points_summary(entry)['earned_points'], 5)

    def test_wrong_submission_can_skip_flick_and_continue(self):
        self.start_hunt(); self.scan_shop(self.stops[0])
        self.client.post(self.url('questions', self.hunt.pk), self.answers(self.stops[0], 'A'))
        visit = Visit.objects.get()
        self.assertEqual(self.client.post(self.url('skip_selfie', self.hunt.pk), {'visit_id': str(visit.pk)}).status_code, 302)
        visit.refresh_from_db()
        self.assertIsNotNone(visit.completed_at)
        self.assertContains(self.client.get(self.url('progress', self.hunt.pk)), 'PRIVATE CLUE 2')

    def test_wrong_submission_flick_approval_keeps_deduction_and_awards_bonus_once(self):
        from jobs.models import Flick
        from jobs.flick_moderation import review_flick
        entry = self.start_hunt(); self.scan_shop(self.stops[0])
        self.client.post(self.url('questions', self.hunt.pk), self.answers(self.stops[0], 'A'))
        visit = Visit.objects.get()
        response = self.client.post('/flicks/post/', {'hunt_visit': str(visit.pk), 'title': 'My shop post', 'caption': 'Visited this shop during the hunt.'},
                                    HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertTrue(response.json()['success'])
        visit.refresh_from_db()
        self.assertIsNotNone(visit.completed_at)
        self.assertEqual(points_summary(entry)['earned_points'], 5)
        self.assertEqual(points_summary(entry)['pending_points'], 10)
        review_flick(self.admin, visit.flick_id, 'approved', reviewed=True)
        review_flick(self.admin, visit.flick_id, 'approved', reviewed=True)
        self.assertEqual(points_summary(entry)['earned_points'], 15)
        self.assertEqual(PointEvent.objects.filter(kind='wrong').count(), 1)
        self.assertFalse(PointEvent.objects.filter(kind='quiz').exists())

    def test_selfie_and_consent_required_and_nonimage_rejected(self):
        self.start_hunt(); self.scan_shop(self.stops[0])
        self.client.post(self.url('questions', self.hunt.pk), self.answers(self.stops[0]))
        self.client.post(self.url('selfie', self.hunt.pk), {'consent': 'on'})
        self.client.post(self.url('selfie', self.hunt.pk), {'selfie': self.photo()})
        response = self.client.post(self.url('selfie', self.hunt.pk), {'selfie': SimpleUploadedFile('fake.jpg', b'<script>bad()</script>'), 'consent': 'on'})
        self.assertContains(response, 'Choose a valid JPEG')
        self.assertIsNone(Visit.objects.get().completed_at)

    def test_selfie_unlocks_next_clue_once_and_is_private_without_metadata(self):
        entry = self.start_hunt(); self.scan_shop(self.stops[0])
        self.client.post(self.url('questions', self.hunt.pk), self.answers(self.stops[0]))
        self.client.post(self.url('selfie', self.hunt.pk), {'selfie': self.photo(metadata=True), 'consent': 'on'})
        visit = Visit.objects.get()
        self.assertTrue(visit.completed_at)
        with visit.selfie.open('rb') as file:
            self.assertFalse(Image.open(file).getexif())
        with self.assertRaises(ValueError):
            _ = visit.selfie.url
        response = self.client.get(self.url('progress', self.hunt.pk))
        self.assertContains(response, 'PRIVATE CLUE 2')
        duplicate = self.client.post(self.url('selfie', self.hunt.pk), {'selfie': self.photo(), 'consent': 'on'})
        self.assertEqual(duplicate.status_code, 404)
        self.assertEqual(entry.visits.filter(completed_at__isnull=False).count(), 1)
        image_url = self.url('selfie_image', visit.pk)
        response = self.client.get(image_url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Cache-Control'], 'private, no-store')
        b''.join(response.streaming_content)
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(image_url).status_code, 403)
        self.client.force_login(self.admin)
        response = self.client.get(image_url); self.assertEqual(response.status_code, 200); b''.join(response.streaming_content)
        self.client.logout()
        self.assertEqual(self.client.get(image_url).status_code, 302)

    def test_full_two_shop_hunt_finishes_and_cannot_repeat(self):
        entry = self.start_hunt()
        for stop in self.stops:
            self.complete_stop(stop)
        entry.refresh_from_db()
        self.assertIsNotNone(entry.completed_at)
        self.assertEqual(entry.visits.filter(completed_at__isnull=False).count(), 2)
        self.assertContains(self.client.get(self.url('progress', self.hunt.pk)), 'Treasure Hunt completed!')
        self.start_hunt()
        self.assertEqual(Participation.objects.count(), 1)
        before = list(PointEvent.objects.values_list('pk', 'amount'))
        self.assertRedirects(self.scan_shop(self.stops[0]), self.url('progress', self.hunt.pk))
        self.assertEqual(list(PointEvent.objects.values_list('pk', 'amount')), before)

    def test_public_flick_requires_submitted_answers_and_ownership(self):
        from jobs.models import Flick
        self.start_hunt(); self.scan_shop(self.stops[0])
        visit = Visit.objects.get()
        endpoint = '/flicks/post/?hunt_visit=' + str(visit.pk)
        self.assertEqual(self.client.get(endpoint).status_code, 403)
        self.assertEqual(self.client.post('/flicks/post/', {'hunt_visit': str(visit.pk), 'title': 'Bypass'},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest').status_code, 403)
        self.assertEqual(Flick.objects.count(), 0)
        self.assertRedirects(self.client.post(self.url('questions', self.hunt.pk), self.answers(self.stops[0], 'A')), endpoint)
        self.assertContains(self.client.get(endpoint), 'name="hunt_visit"')
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(endpoint).status_code, 404)

    def test_public_flick_submission_unlocks_clue_but_bonus_waits_for_approval(self):
        from jobs.models import Flick
        from jobs.flick_moderation import review_flick
        entry = self.start_hunt(); self.scan_shop(self.stops[0])
        self.client.post(self.url('questions', self.hunt.pk), self.answers(self.stops[0]))
        visit = Visit.objects.get()
        with override_settings(FLICKS_PRIVATE_ROOT=self.file_dir / 'flicks', MEDIA_ROOT=self.file_dir / 'public'):
            response = self.client.post('/flicks/post/', {'hunt_visit': str(visit.pk), 'title': 'My shop visit',
                'image': self.photo()}, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
            self.assertEqual(response.status_code, 200, response.content)
            self.assertEqual(response.json()['url'], self.url('progress', self.hunt.pk))
            progress = self.client.get(response.json()['url'])
            self.assertTrue(progress.context['show_clue_popup'])
            self.assertContains(progress, 'data-next-clue-popup')
            self.assertContains(progress, 'PRIVATE CLUE 2')
            self.assertFalse(self.client.get(response.json()['url']).context['show_clue_popup'])
            visit.refresh_from_db()
            flick = Flick.objects.get(pk=visit.flick_id)
            self.assertEqual(flick.moderation_status, 'pending')
            self.assertIsNotNone(visit.completed_at)
            self.assertEqual(points_summary(entry)['earned_points'], 20)
            self.assertEqual(points_summary(entry)['pending_points'], 10)
            self.assertNotContains(self.client.get('/flicks/'), 'My shop visit')
            duplicate = self.client.post('/flicks/post/', {'hunt_visit': str(visit.pk)}, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
            self.assertTrue(duplicate.json()['success'])
            self.assertFalse(self.client.get(duplicate.json()['url']).context['show_clue_popup'])
            self.assertEqual(Flick.objects.count(), 1)
            review_flick(self.admin, flick.pk, 'rejected', reason='Shop not visible.', reviewed=True)
            self.assertEqual(points_summary(entry)['earned_points'], 20)
            self.assertEqual(points_summary(entry)['pending_points'], 0)
            visit.refresh_from_db(); self.assertIsNotNone(visit.completed_at)
            review_flick(self.admin, flick.pk, 'approved', reviewed=True)
            review_flick(self.admin, flick.pk, 'approved', reviewed=True)
            self.assertEqual(points_summary(entry)['earned_points'], 30)
            self.assertEqual(points_summary(entry)['pending_points'], 0)
            self.assertEqual(PointEvent.objects.filter(visit=visit, kind='selfie').count(), 1)
            flick.image.delete(save=False)

    def test_optional_late_flick_does_not_replay_completed_quiz(self):
        self.start_hunt(); self.scan_shop(self.stops[0])
        self.client.post(self.url('questions', self.hunt.pk), self.answers(self.stops[0]))
        visit = Visit.objects.get()
        self.client.post(self.url('skip_selfie', self.hunt.pk), {'visit_id': str(visit.pk)})
        before = list(PointEvent.objects.values_list('pk', 'amount'))
        self.assertEqual(self.client.get('/flicks/post/?hunt_visit=' + str(visit.pk)).status_code, 200)
        self.assertEqual(list(PointEvent.objects.values_list('pk', 'amount')), before)

    def test_final_shop_upload_shows_completion_popup(self):
        Stop.objects.filter(pk=self.stops[1].pk).delete()
        self.start_hunt(); self.scan_shop(self.stops[0])
        self.client.post(self.url('questions', self.hunt.pk), self.answers(self.stops[0]))
        visit = Visit.objects.get()
        response = self.client.post('/flicks/post/', {'hunt_visit': str(visit.pk), 'caption': 'Final shop visit'},
                                    HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertTrue(response.json()['success'])
        progress = self.client.get(response.json()['url'])
        self.assertTrue(progress.context['show_clue_popup'])
        self.assertIsNotNone(progress.context['entry'].completed_at)
        self.assertContains(progress, 'id="next-clue-title">Treasure Hunt completed!')

    def test_admin_errors_identify_duplicate_business_or_position(self):
        from .forms import StopForm
        hunt = Hunt.objects.create(title='Editable shops', pincode='600073')
        Stop.objects.create(hunt=hunt, shop=self.stops[0].shop, position=1, clue='First')
        duplicate_shop = StopForm({'shop': self.stops[0].shop_id, 'position': 2, 'clue': 'Next'}, hunt=hunt)
        self.assertFalse(duplicate_shop.is_valid())
        self.assertIn('shop', duplicate_shop.errors)
        self.assertNotIn('position', duplicate_shop.errors)
        duplicate_position = StopForm({'shop': self.stops[1].shop_id, 'position': 1, 'clue': 'Next'}, hunt=hunt)
        self.assertFalse(duplicate_position.is_valid())
        self.assertIn('position', duplicate_position.errors)
        valid = StopForm({'shop': self.stops[1].shop_id, 'position': 2, 'clue': 'Next'}, hunt=hunt)
        self.assertTrue(valid.is_valid(), valid.errors)

    def test_scan_accepts_only_matching_current_shop_url(self):
        self.start_hunt()
        endpoint = self.url('scan', self.hunt.pk)
        self.assertEqual(self.client.post(endpoint, {'qr_value': 'https://evil.example/anything'}).status_code, 400)
        self.assertEqual(self.client.post(endpoint, {'qr_value': str(self.stops[1].qr_token)}).status_code, 400)
        response = self.client.post(endpoint, {'qr_value': 'http://testserver' + self.url('check_in', self.stops[0].qr_token)})
        self.assertRedirects(response, self.url('check_in', self.stops[0].qr_token), fetch_redirect_response=False)

    def test_pause_blocks_every_mutation_and_keeps_progress(self):
        self.start_hunt(); self.scan_shop(self.stops[0])
        Hunt.objects.filter(pk=self.hunt.pk).update(active=False)
        self.assertEqual(self.client.post(self.url('questions', self.hunt.pk), self.answers(self.stops[0])).status_code, 403)
        self.assertEqual(self.scan_shop(self.stops[0]).status_code, 403)
        self.assertContains(self.client.get(self.url('progress', self.hunt.pk)), 'Your progress has been saved')

    def test_manager_and_qr_permissions_are_super_admin_only(self):
        endpoints = [self.url('manage'), self.url('manage_hunt', self.hunt.pk), self.url('print_qr', self.stops[0].pk), self.url('qr_image', self.stops[0].pk)]
        for actor in (self.player, self.staff):
            self.client.force_login(actor)
            for endpoint in endpoints:
                self.assertEqual(self.client.get(endpoint).status_code, 403)
        self.client.force_login(self.admin)
        for endpoint in endpoints:
            self.assertEqual(self.client.get(endpoint).status_code, 200)
        response = self.client.get(self.url('qr_image', self.stops[0].pk))
        self.assertEqual(response['Content-Type'], 'image/png')
        self.assertTrue(response.content.startswith(b'\x89PNG'))

    def test_admin_cannot_modify_started_route_or_publish_incomplete_hunt(self):
        self.start_hunt()
        self.client.force_login(self.admin)
        self.client.post(self.url('manage_hunt', self.hunt.pk), {'action': 'pause'})
        self.assertEqual(self.client.get(self.url('edit_stop', self.hunt.pk, self.stops[0].pk)).status_code, 403)
        draft = Hunt.objects.create(title='Draft', pincode='600073')
        self.client.post(self.url('manage_hunt', draft.pk), {'action': 'publish'})
        draft.refresh_from_db(); self.assertFalse(draft.active)
        Stop.objects.create(hunt=draft, shop=self.stops[0].shop, position=2, clue='Gap')
        self.client.post(self.url('manage_hunt', draft.pk), {'action': 'publish'})
        draft.refresh_from_db(); self.assertFalse(draft.active)

    def test_admin_requires_at_least_one_question_and_active_same_pin_shop(self):
        self.client.force_login(self.admin)
        draft = Hunt.objects.create(title='New route', pincode='600073')
        payload = {'shop': self.stops[0].shop_id, 'position': 1, 'clue': 'Find the first shop', 'questions-TOTAL_FORMS': 0, 'questions-INITIAL_FORMS': 0}
        for n in range(5):
            for key, value in {'text': f'Q {n}', 'option_a': 'A one', 'option_b': 'B two', 'option_c': 'C three', 'option_d': 'D four', 'correct_option': 'C'}.items():
                payload[f'questions-{n}-{key}'] = value
        response = self.client.post(self.url('add_stop', draft.pk), payload)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(draft.stops.exists())
        payload['questions-TOTAL_FORMS'] = 5
        self.assertEqual(self.client.post(self.url('add_stop', draft.pk), payload).status_code, 302)
        self.assertEqual(draft.stops.get().questions.count(), 5)
        self.client.post(self.url('manage_hunt', draft.pk), {'action': 'publish'})
        draft.refresh_from_db(); self.assertTrue(draft.active)

    def test_csrf_is_required_for_state_changes(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.player)
        self.assertEqual(client.post(self.url('start', self.hunt.pk)).status_code, 403)
        self.assertEqual(Participation.objects.count(), 0)

    def test_single_question_shop_can_publish_and_complete_quiz(self):
        self.client.force_login(self.admin)
        hunt = Hunt.objects.create(title='One question hunt', pincode='600073')
        payload = {'shop': self.stops[0].shop_id, 'position': 1, 'clue': 'One shop',
                   'questions-TOTAL_FORMS': 5, 'questions-INITIAL_FORMS': 0}
        for key, value in {'text': 'One question?', 'option_a': 'First', 'option_b': 'Second',
                           'option_c': 'Third', 'option_d': 'Fourth', 'correct_option': 'A'}.items():
            payload[f'questions-0-{key}'] = value
        self.assertEqual(self.client.post(self.url('add_stop', hunt.pk), payload).status_code, 302)
        stop = hunt.stops.get()
        self.assertEqual(stop.questions.count(), 1)
        self.assertEqual(hunt.configuration_errors(), [])
        self.client.post(self.url('manage_hunt', hunt.pk), {'action': 'publish'})
        hunt.refresh_from_db(); self.assertTrue(hunt.active)
        self.client.force_login(self.player)
        self.client.post(self.url('start', hunt.pk))
        self.scan_shop(stop)
        response = self.client.post(self.url('questions', hunt.pk), {f'q_{stop.questions.get().pk}': 'A'})
        self.assertEqual(response.status_code, 302)
        visit = Visit.objects.get(stop=stop)
        self.assertIsNotNone(visit.quiz_passed_at)
        self.assertEqual(visit.point_events.count(), 2)

    def test_home_bottom_navigation_omits_health(self):
        import re
        response = self.client.get('/explore/')
        nav = re.search(r'<nav class="opc-bottom-nav".*?</nav>', response.content.decode(), re.S).group()
        self.assertNotIn('/health/', nav)
        self.assertIn('/flicks/', nav)

    def test_nonconsecutive_positions_publish_and_preserve_qr_progress(self):
        from .views import current_stop
        self.hunt.active = False; self.hunt.save()
        Stop.objects.filter(pk=self.stops[0].pk).update(position=3)
        Stop.objects.filter(pk=self.stops[1].pk).update(position=8)
        self.assertEqual(self.hunt.configuration_errors(), [])
        self.client.force_login(self.admin)
        self.client.post(self.url('manage_hunt', self.hunt.pk), {'action': 'publish'})
        self.hunt.refresh_from_db(); self.assertTrue(self.hunt.active)
        self.client.force_login(self.player)
        entry = self.start_hunt()
        self.assertEqual(current_stop(entry).pk, self.stops[0].pk)
        self.complete_stop(self.stops[0])
        self.assertEqual(current_stop(entry).pk, self.stops[1].pk)
        self.complete_stop(self.stops[1])
        entry.refresh_from_db(); self.assertIsNotNone(entry.completed_at)
        self.assertEqual(list(self.hunt.stops.values_list('position', flat=True)), [3, 8])

    def test_business_deletion_preserves_account_deletion_and_pauses_route(self):
        self.start_hunt()
        shop = self.stops[0].shop
        shop.user.delete()
        self.hunt.refresh_from_db(); self.assertFalse(self.hunt.active)
        self.stops[0].refresh_from_db()
        self.assertIsNone(self.stops[0].shop_id)
        self.assertEqual(self.stops[0].display_shop_name, 'Shop 1')
        self.assertContains(self.client.get(self.url('progress', self.hunt.pk)), 'This hunt is paused')

    def test_correct_quiz_bonus_is_once_only_and_client_points_ignored(self):
        entry = self.start_hunt()
        self.scan_shop(self.stops[0]); self.scan_shop(self.stops[0])
        self.assertEqual(points_summary(entry)['earned_points'], 10)
        self.client.post(self.url('questions', self.hunt.pk), self.answers(self.stops[0], 'B'))
        self.assertEqual(points_summary(entry)['earned_points'], 20)
        Visit.objects.update(last_answer_at=timezone.now() - timedelta(seconds=3))
        payload = self.answers(self.stops[0]); payload['points'] = '9999'
        self.client.post(self.url('questions', self.hunt.pk), payload)
        self.client.post(self.url('questions', self.hunt.pk), payload)
        self.assertEqual(points_summary(entry)['earned_points'], 20)
        self.assertEqual(PointEvent.objects.count(), 2)

    def test_skip_requires_qr_and_five_answers_but_unlocks_next_clue_without_photo(self):
        entry = self.start_hunt()
        endpoint = self.url('skip_selfie', self.hunt.pk)
        self.assertEqual(self.client.get(endpoint).status_code, 405)
        self.assertEqual(self.client.post(endpoint).status_code, 404)
        self.scan_shop(self.stops[0])
        self.assertEqual(self.client.post(endpoint).status_code, 404)
        self.client.post(self.url('questions', self.hunt.pk), self.answers(self.stops[0]))
        visit = Visit.objects.get()
        self.assertEqual(self.client.post(endpoint, {'visit_id': visit.pk}).status_code, 302)
        visit.refresh_from_db()
        self.assertEqual(visit.selfie_status, 'skipped')
        self.assertFalse(visit.selfie)
        self.assertIsNotNone(visit.completed_at)
        self.assertEqual(points_summary(entry)['earned_points'], 20)
        self.assertEqual(points_summary(entry)['pending_points'], 0)
        self.assertContains(self.client.get(self.url('progress', self.hunt.pk)), 'PRIVATE CLUE 2')
        self.assertEqual(self.client.post(endpoint, {'visit_id': visit.pk}).status_code, 404)

    def test_selfie_points_stay_pending_until_super_admin_approves_once(self):
        entry = self.start_hunt(); self.complete_stop(self.stops[0])
        visit = Visit.objects.get()
        self.assertEqual(visit.selfie_status, 'pending')
        self.assertEqual(points_summary(entry)['earned_points'], 20)
        self.assertEqual(points_summary(entry)['pending_points'], 10)
        review = self.url('review_selfie', visit.pk)
        for actor in (self.player, self.other, self.staff):
            self.client.force_login(actor)
            self.assertEqual(self.client.post(review, {'decision': 'approve'}).status_code, 403)
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(review).status_code, 405)
        self.client.post(review, {'decision': 'approve', 'amount': '10000'})
        self.client.post(review, {'decision': 'approve'})
        self.client.post(review, {'decision': 'reject'})
        visit.refresh_from_db(); self.assertEqual(visit.selfie_status, 'approved')
        self.assertEqual(points_summary(entry)['earned_points'], 30)
        self.assertEqual(points_summary(entry)['pending_points'], 0)
        self.assertEqual(PointEvent.objects.filter(kind='selfie').count(), 1)

    def test_rejected_selfie_can_be_replaced_without_repeating_shop_points(self):
        entry = self.start_hunt(); self.complete_stop(self.stops[0])
        visit = Visit.objects.get(); completed_at = visit.completed_at
        self.client.force_login(self.admin)
        self.client.post(self.url('review_selfie', visit.pk), {'decision': 'reject', 'note': 'Please show the shop sign.'})
        self.assertEqual(points_summary(entry)['earned_points'], 20)
        self.assertEqual(points_summary(entry)['pending_points'], 0)
        self.client.force_login(self.player)
        endpoint = self.url('resubmit_selfie', self.hunt.pk, visit.pk)
        self.assertContains(self.client.get(endpoint), 'Please show the shop sign')
        self.client.post(endpoint, {'visit_id': visit.pk, 'selfie': self.photo(), 'consent': 'on'})
        visit.refresh_from_db()
        self.assertEqual(visit.selfie_status, 'pending')
        self.assertEqual(visit.completed_at, completed_at)
        self.client.force_login(self.admin)
        self.client.post(self.url('review_selfie', visit.pk), {'decision': 'approve'})
        self.assertEqual(points_summary(entry)['earned_points'], 30)

    def test_skipped_photo_can_be_added_later_and_stale_skip_cannot_skip_next_shop(self):
        entry = self.start_hunt(); self.scan_shop(self.stops[0])
        self.client.post(self.url('questions', self.hunt.pk), self.answers(self.stops[0]))
        first = Visit.objects.get()
        self.client.post(self.url('skip_selfie', self.hunt.pk), {'visit_id': first.pk})
        self.scan_shop(self.stops[1])
        self.client.post(self.url('questions', self.hunt.pk), self.answers(self.stops[1]))
        self.assertEqual(self.client.post(self.url('skip_selfie', self.hunt.pk), {'visit_id': first.pk}).status_code, 400)
        second = Visit.objects.get(stop=self.stops[1])
        self.assertIsNone(second.completed_at)
        self.client.post(self.url('skip_selfie', self.hunt.pk), {'visit_id': second.pk})
        entry.refresh_from_db(); self.assertIsNotNone(entry.completed_at)
        self.assertEqual(points_summary(entry)['earned_points'], 40)
        self.client.post(self.url('resubmit_selfie', self.hunt.pk, first.pk), {'visit_id': first.pk, 'selfie': self.photo(), 'consent': 'on'})
        self.assertEqual(points_summary(entry)['pending_points'], 10)
        self.assertEqual(points_summary(entry)['earned_points'], 40)
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(self.url('resubmit_selfie', self.hunt.pk, first.pk)).status_code, 404)

    def test_scoreboard_uses_confirmed_ledger_and_private_aliases(self):
        self.player.username = '9876543210'; self.player.save(update_fields=['username'])
        entry = self.start_hunt(); self.complete_stop(self.stops[0])
        response = self.client.get(self.url('ranking', self.hunt.pk))
        self.assertContains(response, f'Explorer {entry.pk}')
        self.assertNotContains(response, self.player.username)
        self.assertContains(response, '20')
        self.assertEqual(response.context['earned_points'], 20)
        self.assertEqual(response.context['pending_points'], 10)
        self.assertEqual(response.context['player_rank'], 1)
        self.client.force_login(self.admin)
        response = self.client.get(self.url('manage_hunt', self.hunt.pk))
        row = list(response.context['entries'])[0]
        self.assertEqual(row.done, 1)
        self.assertEqual(row.earned, 20)
        self.assertEqual(row.pending_selfies, 1)

    def test_points_migration_credits_old_activity_without_auto_approving_photos(self):
        from importlib import import_module
        from django.apps import apps
        from django.db import connection
        entry = self.start_hunt(); self.complete_stop(self.stops[0])
        PointEvent.objects.all().delete()
        Visit.objects.update(selfie_status='none')
        backfill = import_module('treasure_hunt.migrations.0002_visit_review_note_visit_reviewed_at_and_more').credit_existing_activity
        from types import SimpleNamespace
        editor = SimpleNamespace(connection=connection)
        backfill(apps, editor); backfill(apps, editor)
        self.assertEqual(points_summary(entry)['earned_points'], 20)
        self.assertEqual(PointEvent.objects.count(), 2)
        self.assertEqual(Visit.objects.get().selfie_status, 'pending')

    def test_landing_activity_links_and_join_guidance(self):
        response = self.client.get(self.url('index'))
        self.assertContains(response, self.url('play'))
        self.assertNotContains(response, 'How to play')
        for activity in ('scan', 'questions', 'selfie'):
            response = self.client.get(self.url('action', activity))
            self.assertContains(response, 'Join a hunt first')
            self.assertContains(response, self.url('detail', self.hunt.pk))
        self.client.logout()
        response = self.client.get(self.url('action', 'selfie'))
        self.assertEqual(response.status_code, 302)
        self.assertIn('/login/', response.url)

    def test_activity_shortcuts_follow_current_shop_gates(self):
        self.start_hunt()
        self.assertRedirects(self.client.get(self.url('action', 'scan')), self.url('scan', self.hunt.pk))
        self.assertRedirects(self.client.get(self.url('action', 'selfie')), self.url('scan', self.hunt.pk))
        self.scan_shop(self.stops[0])
        self.assertRedirects(self.client.get(self.url('action', 'selfie')), self.url('questions', self.hunt.pk))
        self.client.post(self.url('questions', self.hunt.pk), self.answers(self.stops[0]))
        self.assertRedirects(self.client.get(self.url('action', 'selfie')), '/flicks/post/?hunt_visit=' + str(Visit.objects.get(stop=self.stops[0], participation__user=self.player).pk))
        self.assertEqual(PointEvent.objects.count(), 2)

    def test_treasure_feature_link_preserves_existing_homepage(self):
        self.client.logout()
        self.assertRedirects(self.client.get(reverse('home')), self.url('index'))
        response = self.client.get(reverse('explore'))
        self.assertContains(response, 'Everything nearby.')
        self.assertContains(response, 'href="/treasure-hunt/"')
        response = self.client.get(self.url('index'))
        self.assertContains(response, 'images/play-local-hero.webp')
        self.assertContains(response, 'Participate local.')
        self.assertNotContains(response, 'th-game-footer')
        self.assertContains(response, 'mobile-nav')

    def test_points_page_shows_only_current_players_scores_and_fixed_navigation(self):
        entry = self.start_hunt()
        self.scan_shop(self.stops[0])
        other_entry = Participation.objects.create(user=self.other, hunt=self.hunt)
        for stop in self.stops:
            visit = Visit.objects.create(participation=other_entry, stop=stop, scanned_at=timezone.now())
            PointEvent.objects.create(visit=visit, kind='qr', amount=10)
        response = self.client.get(self.url('points'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['total_points'], 10)
        self.assertEqual([row.pk for row in response.context['entries']], [entry.pk])
        self.assertContains(response, 'href="/explore/#all-features"')
        self.assertContains(response, '<span>Flick</span>')
        self.client.logout()
        self.assertEqual(self.client.get(self.url('points')).status_code, 302)

    def test_reference_landing_uses_confirmed_points_and_current_local_offers(self):
        from jobs.models import LocalOffer
        self.start_hunt()
        self.scan_shop(self.stops[0])
        other_entry = Participation.objects.create(user=self.other, hunt=self.hunt)
        other_visit = Visit.objects.create(participation=other_entry, stop=self.stops[0], scanned_at=timezone.now())
        PointEvent.objects.create(visit=other_visit, kind='qr', amount=10)
        PointEvent.objects.create(visit=other_visit, kind='quiz', amount=10)
        valid = LocalOffer.objects.create(owner=self.player, title='Local deal', business_name='Local shop', discount_text='10% off')
        LocalOffer.objects.create(owner=self.player, title='Expired', business_name='Local shop', discount_text='Old deal', valid_until=timezone.localdate()-timedelta(days=1))
        LocalOffer.objects.create(owner=self.player, title='Inactive', business_name='Local shop', discount_text='Inactive deal', is_active=False)
        User.objects.filter(pk=self.other.pk).update(pincode='600100')
        LocalOffer.objects.create(owner=self.other, title='Outside launch area', business_name='Other shop', discount_text='Other deal')
        response = self.client.get(self.url('index'))
        self.assertEqual(response.context['landing_points'], 10)
        self.assertEqual([offer.pk for offer in response.context['landing_offers']], [valid.pk])
        self.assertContains(response, self.url('play'))
        self.assertContains(response, reverse('offer_store', args=[valid.pk]))
        self.assertContains(response, 'images/play-local-hero.webp')
        self.client.logout()
        response = self.client.get(self.url('index'))
        self.assertEqual(response.context['landing_points'], 0)
        self.assertContains(response, self.url('account') + '?intent=participate')
        self.assertContains(response, self.url('account') + '?intent=shop')
