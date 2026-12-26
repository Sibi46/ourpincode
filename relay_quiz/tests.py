from datetime import timedelta
import io
import tempfile
from PIL import Image
from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from urllib.parse import quote
from unittest.mock import patch
from django.core.cache import cache
from django.db import IntegrityError, transaction
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from jobs.models import User
from .models import Challenge, Question, Run, Attempt, AnswerCredit, ShareCredit
from .services import user_score

@override_settings(ALLOWED_HOSTS=['testserver'], SECURE_SSL_REDIRECT=False, PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class RelayQuizTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.player = User.objects.create_user('relay-player', password='local-test', pincode='600073')
        cls.friend = User.objects.create_user('relay-friend', password='local-test', pincode='600073')
        cls.third = User.objects.create_user('relay-third', password='local-test', pincode='600073')
        cls.admin = User.objects.create_user('relay-admin', password='local-test', admin_role='super_admin', pincode='600073')
        cls.staff = User.objects.create_user('relay-staff', is_staff=True, pincode='600073')
        cls.challenge = Challenge.objects.create(title='Local Relay', active=True)
        cls.questions = [Question.objects.create(challenge=cls.challenge, text='Private bank question '+str(i), option_a='First', option_b='Second', option_c='Third', option_d='Fourth', correct_answer='B') for i in range(3)]
    def setUp(self):
        files=tempfile.TemporaryDirectory(prefix='.relay-image-test-', dir=settings.BASE_DIR)
        media=override_settings(MEDIA_ROOT=files.name);media.enable()
        self.addCleanup(files.cleanup);self.addCleanup(media.disable)
        cache.clear()
        self.client.force_login(self.player)
    def url(self, name, *args):
        return reverse('relay_quiz:'+name,args=args)
    def start(self, user=None, invite=''):
        user=user or self.player
        self.client.force_login(user)
        response=self.client.post(self.url('start',self.challenge.pk),{'invite':invite})
        self.assertEqual(response.status_code,302)
        return Run.objects.get(challenge=self.challenge,user=user)
    def answer(self, run, value='B', extra=None):
        run.refresh_from_db()
        return self.client.post(self.url('answer',self.challenge.pk),{'attempt':str(run.current_attempt_id),'answer':value,**(extra or {})})
    def solved_run(self, user=None, invite=''):
        run=self.start(user,invite)
        self.answer(run)
        run.refresh_from_db()
        return run
    def test_public_pages_and_authenticated_post_start(self):
        self.client.logout()
        for path in [self.url('index'),self.url('detail',self.challenge.pk)]:
            self.assertEqual(self.client.get(path).status_code,200)
        self.assertEqual(self.client.get(self.url('start',self.challenge.pk)).status_code,302)
        self.assertEqual(Run.objects.count(),0)
        self.client.force_login(self.player)
        self.assertEqual(self.client.get(self.url('start',self.challenge.pk)).status_code,405)
        secure=Client(enforce_csrf_checks=True);secure.force_login(self.player)
        self.assertEqual(secure.post(self.url('start',self.challenge.pk)).status_code,403)
        self.assertEqual(Run.objects.count(),0)
    def test_correct_answer_credits_once_and_exposes_share_actions(self):
        run=self.start();attempt=run.current_attempt
        self.answer(run,extra={'points':'99999','user':self.friend.pk})
        self.assertEqual(user_score(self.player),{'answers':10,'sharing':0,'total':10})
        response=self.client.get(self.url('progress',self.challenge.pk))
        self.assertContains(response,'Copy link');self.assertContains(response,'https://wa.me/')
        self.assertContains(response,self.url('invite',run.share_token))
        self.client.post(self.url('answer',self.challenge.pk),{'attempt':str(attempt.pk),'answer':'B'})
        self.assertEqual(AnswerCredit.objects.count(),1)
        self.assertEqual(user_score(self.player)['total'],10)
    def test_wrong_answer_changes_question_without_deduction_or_answer_leak(self):
        run=self.start();first=run.current_attempt
        self.answer(run,'A');run.refresh_from_db()
        self.assertNotEqual(run.current_attempt.question_id,first.question_id)
        self.assertNotEqual(run.current_attempt_id,first.pk)
        self.assertEqual(user_score(self.player)['total'],0)
        response=self.client.get(self.url('progress',self.challenge.pk))
        self.assertNotContains(response,'name="correct_answer"');self.assertNotContains(response,'data-copy-relay')
        self.assertNotContains(response,'Private bank question '+str(self.questions.index(first.question)))
        self.assertContains(response,'No points deducted')
        current=run.current_attempt_id
        self.client.post(self.url('answer',self.challenge.pk),{'attempt':str(first.pk),'answer':'B'})
        run.refresh_from_db();self.assertEqual(run.current_attempt_id,current)
        self.assertEqual(AnswerCredit.objects.count(),0)
    def test_wrong_questions_cycle_and_previously_solved_questions_never_recredit(self):
        run=self.start();self.answer(run)
        self.client.post(self.url('next',self.challenge.pk));run.refresh_from_db()
        for _ in range(6):
            previous=run.current_attempt.question_id
            self.answer(run,'A');run.refresh_from_db()
            self.assertNotEqual(run.current_attempt.question_id,previous)
        self.assertEqual(AnswerCredit.objects.count(),1)
        self.assertEqual(user_score(self.player)['total'],10)
    def test_friend_correct_awards_parent_once_and_relay_continues(self):
        parent=self.solved_run()
        friend=self.start(self.friend,str(parent.share_token))
        self.answer(friend,'A');self.assertEqual(ShareCredit.objects.count(),0)
        self.answer(friend,'B')
        self.assertEqual(user_score(self.friend)['total'],10)
        self.assertEqual(user_score(self.player)['total'],15)
        self.client.post(self.url('next',self.challenge.pk));self.answer(friend)
        self.assertEqual(user_score(self.friend)['total'],20)
        self.assertEqual(ShareCredit.objects.count(),1)
        third=self.solved_run(self.third,str(friend.share_token))
        self.assertEqual(user_score(self.third)['total'],10)
        self.assertEqual(user_score(self.friend)['total'],25)
        self.assertEqual(ShareCredit.objects.count(),2)
    def test_invitation_must_be_earned_and_get_never_creates_participation(self):
        run=self.start()
        self.client.logout()
        self.assertEqual(self.client.get(self.url('invite',run.share_token)).status_code,404)
        self.client.force_login(self.player);self.answer(run)
        self.client.logout();response=self.client.get(self.url('invite',run.share_token))
        self.assertEqual(response.status_code,200)
        self.assertContains(response,'Sign in to start');self.assertContains(response,'return_to=')
        self.assertEqual(Run.objects.count(),1);self.assertEqual(ShareCredit.objects.count(),0)
    def test_self_and_changing_invites_do_not_reassign_credit(self):
        parent=self.solved_run()
        self.start(self.player,str(parent.share_token))
        parent.refresh_from_db();self.assertIsNone(parent.inviter)
        friend=self.solved_run(self.friend)
        self.start(self.friend,str(parent.share_token))
        friend.refresh_from_db();self.assertEqual(friend.inviter_id,parent.pk)
        third=self.solved_run(self.third,str(parent.share_token))
        self.start(self.third,str(friend.share_token))
        third.refresh_from_db();self.assertEqual(third.inviter_id,parent.pk)
        self.assertEqual(ShareCredit.objects.count(),1)
    def test_ownership_and_missing_or_invalid_answer_inputs(self):
        run=self.start();self.client.force_login(self.friend)
        self.assertEqual(self.client.get(self.url('progress',self.challenge.pk)).status_code,404)
        own=self.start(self.friend)
        self.assertEqual(self.client.post(self.url('answer',self.challenge.pk),{'attempt':str(run.current_attempt_id),'answer':'B'}).status_code,404)
        self.assertEqual(self.client.post(self.url('answer',self.challenge.pk),{'attempt':'bogus','answer':'B'}).status_code,400)
        self.answer(own,'ZZ');self.assertEqual(AnswerCredit.objects.count(),0)
        self.assertEqual(Attempt.objects.filter(answered_at__isnull=False).count(),0)
    def test_paused_challenge_preserves_progress_and_prevents_awards(self):
        run=self.start();Challenge.objects.filter(pk=self.challenge.pk).update(active=False)
        self.answer(run)
        self.assertEqual(AnswerCredit.objects.count(),0)
        self.assertEqual(self.client.get(self.url('progress',self.challenge.pk)).status_code,200)
        self.assertEqual(self.client.post(self.url('start',self.challenge.pk)).status_code,302)
    def test_super_admin_only_question_and_reward_setup(self):
        for user in [self.player,self.staff]:
            self.client.force_login(user)
            self.assertEqual(self.client.get(self.url('manage')).status_code,403)
            self.assertEqual(self.client.post(self.url('add_question',self.challenge.pk),{}).status_code,403)
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(self.url('manage')).status_code,200)
        response=self.client.post(self.url('manage'),{'title':'New draft','description':'For local friends','answer_points':20,'share_points':7})
        self.assertEqual(response.status_code,302)
        challenge=Challenge.objects.get(title='New draft');self.assertFalse(challenge.active)
        response=self.client.post(self.url('manage_challenge',challenge.pk),{'title':challenge.title,'answer_points':20,'share_points':7,'active':'on'})
        self.assertContains(response,'at least two active questions')
        self.assertFalse(Challenge.objects.get(pk=challenge.pk).active)
    def test_question_forms_validate_options_lock_used_content_and_can_disable(self):
        run=self.start();q=run.current_attempt.question
        self.client.force_login(self.admin)
        payload={'text':'Changed content','option_a':'X','option_b':'Y','option_c':'Z','option_d':'Q','correct_answer':'A','active':'on'}
        self.client.post(self.url('edit_question',self.challenge.pk,q.pk),payload)
        q.refresh_from_db();self.assertNotEqual(q.text,'Changed content');self.assertEqual(q.correct_answer,'B')
        payload.pop('active');self.client.post(self.url('edit_question',self.challenge.pk,q.pk),payload)
        q.refresh_from_db();self.assertFalse(q.active)
        other=self.challenge.questions.filter(active=True).first()
        self.client.post(self.url('edit_question',self.challenge.pk,other.pk),{'text':other.text,'option_a':'Same','option_b':'Same','option_c':'C','option_d':'D','correct_answer':'B','active':'on'})
        other.refresh_from_db();self.assertEqual(other.option_a,'First')
    def test_reward_rates_are_snapshotted_at_join(self):
        parent=self.solved_run()
        Challenge.objects.filter(pk=self.challenge.pk).update(answer_points=20,share_points=7)
        friend=self.solved_run(self.friend,str(parent.share_token))
        self.assertEqual(user_score(self.friend)['answers'],20)
        self.assertEqual(user_score(self.player)['sharing'],5)
        self.assertEqual(friend.share_points,7)
    def test_database_constraints_reject_duplicate_score_events(self):
        run=self.solved_run()
        with self.assertRaises(IntegrityError),transaction.atomic():
            AnswerCredit.objects.create(run=run,question=run.current_attempt.question,amount=10)
        with self.assertRaises(IntegrityError),transaction.atomic():
            Run.objects.create(challenge=self.challenge,user=self.player)
    def test_home_and_points_page_keep_relay_scores_separate(self):
        self.solved_run()
        response=self.client.get(reverse('treasure_hunt:index'))
        self.assertEqual(response.context['landing_points'],0)
        self.assertEqual(response.context['landing_relay_points'],10)
        response=self.client.get(reverse('treasure_hunt:points'))
        self.assertEqual(response.context['total_points'],0)
        self.assertEqual(response.context['relay_score']['total'],10)
        self.assertContains(response,'Relay Quiz Challenge')
    def test_signup_return_destination_is_internal_safe_and_survives_login(self):
        run=self.solved_run();path=self.url('invite',run.share_token)
        self.client.logout()
        response=self.client.get(reverse('treasure_hunt:account')+'?intent=participate&return_to='+quote(path,safe=''))
        self.assertContains(response,'name="return_to"');self.assertEqual(response.context['account_next'],path)
        response=self.client.get(reverse('treasure_hunt:account')+'?return_to=https://evil.example/')
        self.assertEqual(response.context['account_return'],'')
        response=self.client.post(reverse('treasure_hunt:account'),{'mode':'login','intent':'participate','phone':'9000000001','password':'local-test','return_to':path})
        # Unknown phones do not authenticate or create a participant.
        self.assertEqual(response.status_code,400);self.assertEqual(Run.objects.count(),1)
        self.client.force_login(self.friend)
        self.assertRedirects(self.client.get(reverse('treasure_hunt:account')+'?return_to='+quote(path,safe='')),path)
    def test_stale_next_requests_keep_current_pending_question(self):
        run=self.start();attempt=run.current_attempt_id
        self.client.post(self.url('next',self.challenge.pk));run.refresh_from_db()
        self.assertEqual(run.current_attempt_id,attempt)
        self.assertEqual(Attempt.objects.count(),1)
    def test_share_credit_cannot_repeat_for_different_parent(self):
        parent=self.solved_run();friend=self.solved_run(self.friend,str(parent.share_token));third=self.solved_run(self.third)
        with self.assertRaises(IntegrityError),transaction.atomic():
            ShareCredit.objects.create(inviter=third,recipient=friend,amount=500)
    def test_answer_rate_limit(self):
        run=self.start()
        with patch('jobs.views._rate_limit',return_value=False):
            self.assertEqual(self.answer(run).status_code,429)
        self.assertEqual(AnswerCredit.objects.count(),0)

    def test_successful_verified_signup_returns_to_friend_invitation(self):
        parent=self.solved_run()
        path=self.url('invite',parent.share_token)
        self.client.logout()
        with patch('treasure_hunt.otp.verify_signup',return_value=''),patch('treasure_hunt.otp.consume_signup'):
            response=self.client.post(reverse('treasure_hunt:account'),{'mode':'create','intent':'participate','name':'New Friend','phone':'9000000099','password':'local-test','confirm_password':'local-test','otp':'123456','return_to':path})
        self.assertRedirects(response,path)
        friend=User.objects.get(username='9000000099')
        self.assertFalse(Run.objects.filter(user=friend).exists())
        run=self.start(friend,str(parent.share_token));self.answer(run)
        self.assertEqual(user_score(parent.user)['sharing'],5)

    def test_disabling_current_question_cannot_score_a_stale_answer(self):
        run=self.start();old=run.current_attempt_id
        Question.objects.filter(pk=run.current_attempt.question_id).update(active=False)
        self.answer(run)
        self.assertEqual(AnswerCredit.objects.count(),0)
        self.client.post(self.url('next',self.challenge.pk));run.refresh_from_db()
        self.assertNotEqual(old,run.current_attempt_id)

    def test_challenge_points_are_bounded_and_bank_requires_distinct_options(self):
        self.client.force_login(self.admin)
        response=self.client.post(self.url('manage'),{'title':'Bad reward','answer_points':99999,'share_points':5})
        self.assertEqual(response.status_code,200)
        self.assertFalse(Challenge.objects.filter(title='Bad reward').exists())
        response=self.client.post(self.url('add_question',self.challenge.pk),{'text':'Repeated options','option_a':'Same','option_b':'same','option_c':'Third','option_d':'Fourth','correct_answer':'A','active':'on'})
        self.assertContains(response,'four distinct')

    def image_upload(self, name='question.jpg'):
        content=io.BytesIO()
        image=Image.new('RGB',(120,80),'orange')
        exif=Image.Exif();exif[315]='Private image metadata'
        image.save(content,'JPEG',exif=exif)
        return SimpleUploadedFile(name,content.getvalue(),content_type='image/jpeg')

    def image_question_payload(self, upload=None):
        return {'text':'Look at the illustration and choose an answer','image':upload or self.image_upload(),'image_alt':'An orange rectangle','option_a':'First','option_b':'Second','option_c':'Third','option_d':'Fourth','correct_answer':'B','active':'on'}

    def test_super_admin_question_image_is_sanitized_and_shown_with_options(self):
        self.client.force_login(self.admin)
        response=self.client.post(self.url('add_question',self.challenge.pk),self.image_question_payload(self.image_upload('question.jpeg')))
        self.assertEqual(response.status_code,302)
        item=Question.objects.get(text='Look at the illustration and choose an answer')
        self.assertTrue(item.image.name.startswith('relay_questions/'))
        self.assertTrue(item.image.name.endswith('.jpg'))
        with item.image.open('rb') as stream:
            with Image.open(stream) as image:
                self.assertEqual(image.size,(120,80));self.assertFalse(image.getexif())
        run=self.start();Question.objects.exclude(pk=item.pk).update(active=False)
        run.current_attempt=None;run.save(update_fields=['current_attempt'])
        self.client.post(self.url('next',self.challenge.pk))
        response=self.client.get(self.url('progress',self.challenge.pk))
        self.assertContains(response,item.image.url);self.assertContains(response,'An orange rectangle')
        self.assertContains(response,'name="answer"',count=4)

    def test_invalid_or_oversize_images_are_rejected(self):
        self.client.force_login(self.admin)
        svg=SimpleUploadedFile('image.svg',b'<svg><script>alert(1)</script></svg>',content_type='image/svg+xml')
        response=self.client.post(self.url('add_question',self.challenge.pk),self.image_question_payload(svg))
        self.assertEqual(response.status_code,200)
        self.assertFalse(Question.objects.filter(text='Look at the illustration and choose an answer').exists())
        image=self.image_upload();big=SimpleUploadedFile('big.jpg',image.read()+b'x'*(5*1024*1024),content_type='image/jpeg')
        response=self.client.post(self.url('add_question',self.challenge.pk),self.image_question_payload(big))
        self.assertContains(response,'no larger than 5 MB')
        self.assertFalse(Question.objects.filter(text='Look at the illustration and choose an answer').exists())

    def test_used_question_image_is_locked_and_replacement_cleans_old_unused_file(self):
        self.client.force_login(self.admin)
        self.client.post(self.url('add_question',self.challenge.pk),self.image_question_payload())
        item=Question.objects.get(text='Look at the illustration and choose an answer');old=item.image.name;storage=item.image.storage
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(self.url('edit_question',self.challenge.pk,item.pk),self.image_question_payload())
        item.refresh_from_db();self.assertNotEqual(item.image.name,old);self.assertFalse(storage.exists(old))
        run=self.start();Attempt.objects.create(run=run,question=item)
        locked=item.image.name
        self.client.force_login(self.admin)
        self.client.post(self.url('edit_question',self.challenge.pk,item.pk),self.image_question_payload())
        item.refresh_from_db();self.assertEqual(item.image.name,locked)

    def test_answer_popup_is_one_time_for_correct_and_wrong_without_score_changes(self):
        run=self.start();first=run.current_attempt_id
        self.answer(run,'A')
        response=self.client.get(self.url('progress',self.challenge.pk))
        self.assertContains(response,'data-auto-open="true"')
        self.assertContains(response,'Challenge your friends')
        self.assertContains(response,'Not quite.')
        self.assertNotContains(response,'data-copy-relay')
        self.assertEqual(user_score(self.player)['total'],0)
        response=self.client.get(self.url('progress',self.challenge.pk))
        self.assertNotContains(response,'data-auto-open="true"')
        self.answer(run,'B')
        response=self.client.get(self.url('progress',self.challenge.pk))
        self.assertContains(response,'data-auto-open="true"')
        self.assertContains(response,'data-copy-relay',count=2)
        self.assertContains(response,'Correct answer!')
        self.assertEqual(user_score(self.player)['total'],10)
        self.assertNotContains(self.client.get(self.url('progress',self.challenge.pk)),'data-auto-open="true"')
        self.client.post(self.url('answer',self.challenge.pk),{'attempt':str(first),'answer':'B'})
        self.assertNotContains(self.client.get(self.url('progress',self.challenge.pk)),'data-auto-open="true"')
        self.assertEqual(user_score(self.player)['total'],10)

    def test_how_to_play_instructions_on_lobby_detail_and_progress(self):
        self.start()
        for path in [self.url('index'),self.url('detail',self.challenge.pk),self.url('progress',self.challenge.pk)]:
            response=self.client.get(path)
            self.assertContains(response,'How to play' if path!=self.url('detail',self.challenge.pk) else 'How to play and earn points')
            self.assertContains(response,'No points are deducted.')
            self.assertContains(response,'Your friend joins through your link')

    def test_direct_link_member_counts_are_unique_and_separate_from_bonus(self):
        from .services import referral_stats
        parent=self.solved_run()
        self.assertEqual(referral_stats(self.player, parent), {'started':0,'played':0,'correct':0})
        child=self.start(self.friend, str(parent.share_token))
        self.start(self.friend, str(parent.share_token))
        self.assertEqual(referral_stats(self.player, parent), {'started':1,'played':0,'correct':0})
        self.answer(child,'A')
        self.assertEqual(referral_stats(self.player, parent), {'started':1,'played':1,'correct':0})
        self.answer(child)
        self.assertEqual(referral_stats(self.player, parent), {'started':1,'played':1,'correct':1})
        self.assertEqual(user_score(self.player)['sharing'],5)
        self.solved_run(self.third, str(child.share_token))
        self.assertEqual(referral_stats(self.player, parent), {'started':1,'played':1,'correct':1})
        self.client.force_login(self.player)
        for path in [self.url('index'),self.url('progress',self.challenge.pk)]:
            self.assertContains(self.client.get(path),'data-relay-played>1</strong>')
        self.client.logout()
        self.assertNotContains(self.client.get(self.url('index')),'Your link activity')

    def test_relay_schedule_dates_are_inclusive_and_optional(self):
        today=timezone.localdate()
        c=self.challenge
        self.assertTrue(c.is_open)
        c.start_date=today+timedelta(days=1)
        self.assertFalse(c.is_open);self.assertEqual(c.schedule_status,'Upcoming')
        c.start_date=today;c.end_date=today
        self.assertTrue(c.is_open)
        c.start_date=None;c.end_date=today-timedelta(days=1)
        self.assertFalse(c.is_open);self.assertEqual(c.schedule_status,'Ended')
        c.active=False
        self.assertEqual(c.schedule_status,'Paused')

    def test_schedule_blocks_start_next_and_answer_without_changing_points(self):
        parent=self.solved_run()
        child=self.start(self.friend,str(parent.share_token))
        initial=Attempt.objects.count()
        for fields in [{'start_date':timezone.localdate()+timedelta(days=1),'end_date':None}, {'start_date':None,'end_date':timezone.localdate()-timedelta(days=1)}]:
            Challenge.objects.filter(pk=self.challenge.pk).update(**fields)
            self.answer(child)
            self.client.post(self.url('next',self.challenge.pk))
            self.assertEqual(Attempt.objects.count(),initial)
            self.assertEqual(AnswerCredit.objects.filter(run=child).count(),0)
            self.assertEqual(ShareCredit.objects.count(),0)
            response=self.client.get(self.url('progress',self.challenge.pk))
            self.assertNotContains(response,'data-relay-answer-form')
            self.client.force_login(self.third)
            self.client.post(self.url('start',self.challenge.pk))
            self.assertFalse(Run.objects.filter(user=self.third).exists())
            self.client.force_login(self.friend)

    def test_admin_sets_cover_shop_details_and_schedule(self):
        today=timezone.localdate()
        self.client.force_login(self.admin)
        payload={'title':'Shop relay','description':'Play at our local shop','shop_name':'Sample Bakery','owner_name':'Sample Owner','shop_details':'Main Road, open 9 to 6','start_date':str(today),'end_date':str(today+timedelta(days=7)),'answer_points':10,'share_points':5,'cover_image':self.image_upload()}
        response=self.client.post(self.url('manage'),payload)
        self.assertEqual(response.status_code,302)
        item=Challenge.objects.get(title='Shop relay')
        self.assertTrue(item.cover_image.name.startswith('relay_covers/'))
        self.assertEqual(item.shop_name,'Sample Bakery')
        item.active=True;item.save()
        self.client.logout()
        for path in [self.url('index'),self.url('detail',item.pk)]:
            response=self.client.get(path)
            self.assertContains(response,item.cover_image.url)
            self.assertContains(response,'Sample Bakery')
            self.assertContains(response,'Sample Owner')
            self.assertContains(response,'Main Road, open 9 to 6')
        self.client.force_login(self.admin)
        payload.pop('cover_image')
        payload['end_date']=str(today-timedelta(days=1))
        response=self.client.post(self.url('manage'),payload)
        self.assertEqual(response.status_code,200)
        self.assertContains(response,'End date must be on or after the start date.')
        self.assertEqual(Challenge.objects.filter(title='Shop relay').count(),1)

    def test_cover_upload_validation_and_permissions(self):
        payload={'title':'Bad cover','answer_points':10,'share_points':5,'cover_image':SimpleUploadedFile('bad.svg',b'<svg></svg>',content_type='image/svg+xml')}
        self.assertEqual(self.client.post(self.url('manage'),payload).status_code,403)
        self.client.force_login(self.admin)
        payload['cover_image']=SimpleUploadedFile('bad.svg',b'<svg></svg>',content_type='image/svg+xml')
        response=self.client.post(self.url('manage'),payload)
        self.assertEqual(response.status_code,200)
        self.assertFalse(Challenge.objects.filter(title='Bad cover').exists())

    def test_referral_survives_login_lobby_and_plain_start(self):
        parent=self.solved_run()
        self.client.logout()
        self.assertEqual(self.client.get(self.url('invite',parent.share_token)).status_code,200)
        self.assertEqual(Run.objects.count(),1)
        self.client.force_login(self.friend)
        self.client.get(self.url('index'))
        response=self.client.get(self.url('detail',self.challenge.pk))
        self.assertContains(response,str(parent.share_token))
        child=self.start(self.friend)
        self.assertEqual(child.inviter_id,parent.pk)
        self.assertNotIn('relay_invite_'+str(self.challenge.pk),self.client.session)
        self.answer(child)
        self.assertEqual(user_score(self.player)['sharing'],5)
        self.client.post(self.url('next',self.challenge.pk));self.answer(child)
        self.assertEqual(user_score(self.player)['sharing'],5)

    def test_first_saved_invitation_wins_and_existing_run_is_not_reassigned(self):
        first=self.solved_run()
        second=self.solved_run(self.third)
        self.client.logout()
        self.client.get(self.url('invite',first.share_token))
        self.client.get(self.url('invite',second.share_token))
        self.client.force_login(self.friend)
        child=self.start(self.friend,str(second.share_token))
        self.assertEqual(child.inviter_id,first.pk)
        self.answer(child)
        self.client.get(self.url('invite',second.share_token))
        self.start(self.friend,str(second.share_token))
        child.refresh_from_db();self.assertEqual(child.inviter_id,first.pk)
        self.assertEqual(user_score(self.player)['sharing'],5)
        self.assertEqual(user_score(self.third)['sharing'],0)

    def test_pending_invitation_expiry_self_and_other_challenge_are_safe(self):
        parent=self.solved_run()
        self.client.logout();self.client.get(self.url('invite',parent.share_token))
        session=self.client.session
        value=session['relay_invite_'+str(self.challenge.pk)]
        value['seen']=0
        session['relay_invite_'+str(self.challenge.pk)]=value;session.save()
        child=self.start(self.friend)
        self.assertIsNone(child.inviter_id)
        self.answer(child)
        self.assertEqual(user_score(self.player)['sharing'],0)
        self.client.logout();self.client.get(self.url('invite',parent.share_token))
        self.start(self.player)
        parent.refresh_from_db();self.assertIsNone(parent.inviter_id)
        other=Challenge.objects.create(title='Other relay',active=True)
        for i in range(2):
            Question.objects.create(challenge=other,text=str(i),option_a='One',option_b='Two',option_c='Three',option_d='Four',correct_answer='B')
        self.client.logout();self.client.get(self.url('invite',parent.share_token))
        self.client.force_login(self.third)
        self.client.post(self.url('start',other.pk))
        self.assertIsNone(Run.objects.get(challenge=other,user=self.third).inviter_id)

    def test_completed_existing_player_accepts_replay_and_awards_bonus_once(self):
        parent=self.solved_run()
        child=self.solved_run(self.friend)
        for _ in range(2):
            self.client.post(self.url('next',self.challenge.pk));self.answer(child)
        self.assertEqual(user_score(self.friend)['answers'],30)
        self.assertTrue(self.client.get(self.url('progress',self.challenge.pk)).context['complete'])
        old_attempt=Run.objects.get(pk=child.pk).current_attempt_id
        response=self.client.get(self.url('invite',parent.share_token))
        self.assertContains(response,'Accept challenge &amp; play again')
        child.refresh_from_db();self.assertIsNone(child.inviter_id)
        child=self.start(self.friend,str(parent.share_token))
        self.assertEqual(child.inviter_id,parent.pk)
        self.assertIsNotNone(child.invited_at)
        self.assertNotEqual(child.current_attempt_id,old_attempt)
        from .services import referral_stats
        self.assertEqual(referral_stats(self.player,parent),{'started':1,'played':0,'correct':0})
        response=self.client.get(self.url('progress',self.challenge.pk))
        self.assertContains(response,'data-relay-answer-form')
        self.assertTrue(response.context['referral_pending'])
        self.answer(child,'A')
        self.assertEqual(ShareCredit.objects.count(),0)
        self.assertEqual(referral_stats(self.player,parent),{'started':1,'played':1,'correct':0})
        self.answer(child,'B')
        self.assertEqual(user_score(self.friend)['answers'],30)
        self.assertEqual(user_score(self.player)['sharing'],5)
        self.assertEqual(referral_stats(self.player,parent),{'started':1,'played':1,'correct':1})
        self.assertTrue(self.client.get(self.url('progress',self.challenge.pk)).context['complete'])
        count=Attempt.objects.count()
        self.start(self.friend,str(parent.share_token))
        self.client.post(self.url('next',self.challenge.pk))
        self.client.post(self.url('answer',self.challenge.pk),{'attempt':str(old_attempt),'answer':'B'})
        self.assertEqual(ShareCredit.objects.count(),1)
        self.assertEqual(Attempt.objects.count(),count)
        self.assertEqual(user_score(self.friend)['answers'],30)

    def test_returning_player_invitation_survives_login_and_cannot_change_inviter(self):
        parent=self.solved_run()
        child=self.solved_run(self.friend)
        other=self.solved_run(self.third)
        self.client.logout();self.client.get(self.url('invite',parent.share_token))
        self.client.force_login(self.friend)
        response=self.client.get(self.url('detail',self.challenge.pk))
        self.assertContains(response,'Accept challenge &amp; play again')
        child=self.start(self.friend)
        self.assertEqual(child.inviter_id,parent.pk)
        self.client.get(self.url('invite',other.share_token))
        self.start(self.friend,str(other.share_token))
        child.refresh_from_db();self.assertEqual(child.inviter_id,parent.pk)
        self.answer(child)
        self.assertEqual(user_score(self.player)['sharing'],5)
        self.assertEqual(user_score(self.third)['sharing'],0)

    def test_closed_relay_does_not_attach_returning_player_or_issue_replay(self):
        parent=self.solved_run()
        child=self.solved_run(self.friend)
        old_attempt=child.current_attempt_id
        Challenge.objects.filter(pk=self.challenge.pk).update(end_date=timezone.localdate()-timedelta(days=1))
        response=self.client.get(self.url('invite',parent.share_token))
        self.assertFalse(response.context['can_accept'])
        self.assertNotContains(response,'>Accept challenge &amp; play again</button>')
        self.start(self.friend,str(parent.share_token))
        child.refresh_from_db()
        self.assertIsNone(child.inviter_id)
        self.assertEqual(child.current_attempt_id,old_attempt)
        self.assertEqual(ShareCredit.objects.count(),0)
