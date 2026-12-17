from pathlib import Path
from tempfile import TemporaryDirectory

from django.contrib.auth.models import Group, Permission, User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from notifications.utils import build_message_html
from .models import Application, ApplicationVote


def screenshot(color='#6366f1'):
    """Настоящая маленькая PNG-картинка: поле скриншота проверяет, что это изображение."""
    import io
    from django.core.files.uploadedfile import SimpleUploadedFile
    from PIL import Image

    buffer = io.BytesIO()
    Image.new('RGB', (4, 4), color).save(buffer, 'PNG')
    return SimpleUploadedFile('stats.png', buffer.getvalue(), content_type='image/png')


@override_settings(SECURE_SSL_REDIRECT=False)
class ApplicationAdminTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser('boss', 'boss@example.com', 'pass')
        self.candidate = User.objects.create_user('candidate')
        self.application = Application.objects.create(
            user=self.candidate, player_class='Маг', development_plans='Расти'
        )
        self.client.force_login(self.admin)

    def decide(self, decision, **data):
        return self.client.post(
            reverse('admin:reception_application_decision', args=[self.application.pk]),
            {'decision': decision, **data},
        )

    def test_no_add_and_no_votes_section(self):
        self.assertEqual(
            self.client.get(reverse('admin:reception_application_add')).status_code, 403
        )
        with self.assertRaises(Exception):
            reverse('admin:reception_applicationvote_changelist')

    def test_card_shows_application_and_escaped_comments(self):
        voter = User.objects.create_user('voter')
        ApplicationVote.objects.create(
            application=self.application,
            voter=voter,
            vote='for',
            comment='<script>alert(1)</script>',
        )

        response = self.client.get(
            reverse('admin:reception_application_change', args=[self.application.pk])
        )

        self.assertContains(response, 'Расти')
        self.assertContains(response, 'Вынести на голосование')
        self.assertContains(response, '&lt;script&gt;')
        self.assertNotContains(response, '<script>alert(1)</script>')

    def test_decisions_follow_status(self):
        from django.contrib.auth.models import Group
        from notifications.models import Notification

        # Одобрить можно только после голосования.
        self.decide('approve')
        self.application.refresh_from_db()
        self.assertEqual(self.application.status, 'pending')

        self.decide('voting')
        self.application.refresh_from_db()
        self.assertEqual(self.application.status, 'voting')
        self.assertIsNotNone(self.application.approved_at)

        self.decide('approve', add_to_guild='1')
        self.application.refresh_from_db()
        self.assertEqual(self.application.status, 'approved')
        self.assertTrue(self.candidate.groups.filter(name='Член гильдии').exists())
        self.assertEqual(Notification.objects.filter(user=self.candidate).count(), 2)

    def test_reject_requires_reason(self):
        self.decide('reject', reason='  ')
        self.application.refresh_from_db()
        self.assertEqual(self.application.status, 'pending')

        self.decide('reject', reason='Нет скриншотов')
        self.application.refresh_from_db()
        self.assertEqual(
            (self.application.status, self.application.admin_comment),
            ('rejected', 'Нет скриншотов'),
        )

    def test_bulk_voting_counts_only_new_transitions(self):
        from journals.models import ActionEntry
        from notifications.models import Notification

        closed = Application.objects.create(user=self.candidate, status='rejected')
        url = reverse('admin:reception_application_changelist')
        data = {
            'action': 'send_to_voting_action',
            '_selected_action': [self.application.pk, closed.pk],
        }
        self.assertContains(self.client.post(url, data, follow=True), 'Вынесено на голосование: 1')
        self.assertContains(self.client.post(url, data, follow=True), 'Вынесено на голосование: 0')
        self.assertEqual(Notification.objects.filter(user=self.candidate).count(), 1)
        actions = ActionEntry.objects.filter(action=ActionEntry.Action.APPLICATION_VOTING)
        self.assertEqual(actions.count(), 1)

    def test_decisions_from_old_copies_preserve_rejection(self):
        from core.roles import GUILD_GROUP
        from journals.models import ActionEntry
        from notifications.models import Notification
        from . import services

        self.decide('voting')
        voting_copy = Application.objects.get(pk=self.application.pk)
        self.decide('reject', reason='Отказ')

        self.assertFalse(services.send_to_voting(self.application, self.admin))
        self.assertFalse(services.approve(voting_copy, self.admin, add_to_guild=True))
        self.application.refresh_from_db()
        self.assertEqual(self.application.status, 'rejected')
        self.assertEqual(self.application.admin_comment, 'Отказ')
        self.assertFalse(self.candidate.groups.filter(name=GUILD_GROUP).exists())
        self.assertEqual(Notification.objects.filter(user=self.candidate).count(), 2)
        self.assertEqual(ActionEntry.objects.filter(module='reception').count(), 2)


@override_settings(SECURE_SSL_REDIRECT=False)
class ApplicationScreenshotTests(TestCase):
    def setUp(self):
        from django.utils import timezone

        self.media = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(self.settings(MEDIA_ROOT=self.media))
        candidate = User.objects.create_user('candidate')
        self.pa = screenshot()
        self.pz = screenshot('#112233')
        # У старой заявки в базе уже записан путь, а файл может быть возвращён из резервной копии.
        legacy_name = 'applications/screenshots/2025/01/20/stats.png'
        legacy_path = self.media / legacy_name
        legacy_path.parent.mkdir(parents=True)
        legacy_path.write_bytes(self.pa.file.getvalue())
        self.application = Application.objects.create(
            user=candidate,
            status='voting',
            approved_at=timezone.now(),
            screenshot_pa=legacy_name,
            screenshot_pz=self.pz,
        )
        self.card_url = reverse('admin:reception_application_change', args=[self.application.pk])

    def shot_url(self, kind):
        return reverse('admin:reception_application_screenshot', args=[self.application.pk, kind])

    def test_admin_opens_legacy_and_new_screenshots_from_card(self):
        self.client.force_login(User.objects.create_superuser('boss'))
        card = self.client.get(self.card_url)
        for kind, uploaded in [('pa', self.pa), ('pz', self.pz)]:
            with self.subTest(kind=kind):
                url = self.shot_url(kind)
                self.assertContains(card, f'href="{url}"')
                self.assertContains(card, f'src="{url}"')
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response['Content-Type'], 'image/png')
                self.assertIn('no-store', response['Cache-Control'])
                self.assertEqual(b''.join(response.streaming_content), uploaded.file.getvalue())
        self.assertNotContains(card, self.application.screenshot_pa.url)

    def test_guest_member_candidate_and_moderator_cannot_open_images(self):
        from core.roles import GUILD_GROUP

        member = User.objects.create_user('member')
        member.groups.add(Group.objects.get(name=GUILD_GROUP))
        moderator = User.objects.create_user('moderator', is_staff=True)
        moderator.user_permissions.add(Permission.objects.get(codename='view_application'))
        for user in [None, member, self.application.user, moderator]:
            with self.subTest(user=user):
                if user:
                    self.client.force_login(user)
                for kind in ('pa', 'pz'):
                    response = self.client.get(self.shot_url(kind))
                    self.assertIn(response.status_code, (302, 403))
                    self.assertFalse(response.streaming)
        self.assertNotContains(self.client.get(self.card_url), self.shot_url('pa'))
        self.client.force_login(member)
        vote = self.client.get(reverse('reception:application_detail', args=[self.application.pk]))
        self.assertNotContains(vote, self.shot_url('pa'))
        self.assertNotContains(vote, self.application.screenshot_pa.url)

    def test_missing_files_and_unknown_sets_return_404_to_admin(self):
        self.client.force_login(User.objects.create_superuser('boss'))
        self.application.screenshot_pa.delete(save=False)
        Application.objects.filter(pk=self.application.pk).update(screenshot_pz='')
        for kind in ('pa', 'pz', 'unknown'):
            with self.subTest(kind=kind):
                self.assertEqual(self.client.get(self.shot_url(kind)).status_code, 404)

    @override_settings(DEBUG=True)
    def test_dev_media_serves_only_public_files_to_guest(self):
        from config.urls import public_media_patterns, urlpatterns

        # URL для runserver строятся с текущим MEDIA_ROOT при загрузке конфигурации.
        with self.settings(ROOT_URLCONF=tuple(public_media_patterns() + urlpatterns)):
            for shot in (self.application.screenshot_pa, self.application.screenshot_pz):
                self.assertEqual(self.client.get(shot.url).status_code, 404)
            for directory in ('avatars', 'site', 'forum/posts', 'auction/lots'):
                with self.subTest(directory=directory):
                    path = self.media / directory / 'image.png'
                    path.parent.mkdir(parents=True)
                    path.write_bytes(self.pa.file.getvalue())
                    response = self.client.get(f'/media/{directory}/image.png')
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(b''.join(response.streaming_content), self.pa.file.getvalue())


@override_settings(SECURE_SSL_REDIRECT=False)
class GuildMemberReceptionTests(TestCase):
    def test_member_votes_instead_of_applying(self):
        from django.contrib.auth.models import Group

        member = User.objects.create_user('member', password='pass')
        member.groups.add(Group.objects.get(name='Член гильдии'))
        self.client.force_login(member)

        response = self.client.get(reverse('reception:application_form'))

        self.assertRedirects(response, reverse('reception:application_list'))


@override_settings(SECURE_SSL_REDIRECT=False)
class VotingPageTests(TestCase):
    def setUp(self):
        from django.contrib.auth.models import Group
        from django.utils import timezone

        self.member = User.objects.create_user('member', password='pass')
        self.member.groups.add(Group.objects.get(name='Член гильдии'))
        self.candidate = User.objects.create_user('candidate', password='pass')
        self.voting = Application.objects.create(
            user=self.candidate,
            player_class='Маг',
            development_plans='Расти',
            status='voting',
            approved_at=timezone.now(),
        )
        self.client.force_login(self.member)

    def test_tabs_show_history(self):
        from django.utils import timezone

        other = User.objects.create_user('old')
        Application.objects.create(
            user=other,
            player_class='Жрец',
            development_plans='-',
            status='rejected',
            approved_at=timezone.now(),
        )
        # Отклонена на проверке, до голосования не дошла — в истории её нет.
        Application.objects.create(
            user=User.objects.create_user('early'),
            player_class='Жрец',
            development_plans='-',
            status='rejected',
        )

        open_page = self.client.get(reverse('reception:application_list'))
        rejected = self.client.get(reverse('reception:application_list'), {'tab': 'rejected'})
        everything = self.client.get(
            reverse('reception:application_list'), {'tab': 'all', 'q': 'old'}
        )

        self.assertEqual([a.user.username for a in open_page.context['page']], ['candidate'])
        self.assertEqual([a.user.username for a in rejected.context['page']], ['old'])
        self.assertEqual([a.user.username for a in everything.context['page']], ['old'])

    def test_percent_from_for_and_against(self):
        for i, vote in enumerate(['for', 'for', 'for', 'against', 'abstain']):
            ApplicationVote.objects.create(
                application=self.voting, voter=User.objects.create_user(f'v{i}'), vote=vote
            )

        stats = self.client.get(reverse('reception:application_list')).context['page'][0].stats

        self.assertEqual(
            (stats['percent_for'], stats['percent_against'], stats['total']), (75, 25, 5)
        )

    def test_vote_once_and_comment_separately(self):
        vote_url = reverse('reception:application_vote', args=[self.voting.id])
        self.client.post(vote_url, {'vote': 'for', 'comment': ''})
        self.client.post(vote_url, {'vote': 'against'})
        response = self.client.post(
            reverse('reception:application_comment', args=[self.voting.id]),
            {'text': 'Знаю его, норм'},
            HTTP_X_REQUESTED_WITH='fetch',
        )

        self.assertEqual(list(self.voting.votes.values_list('vote', flat=True)), ['for'])
        self.assertEqual(self.voting.comments.get().text, 'Знаю его, норм')
        # Из окна обсуждения возвращается только содержимое окна, без каркаса сайта.
        self.assertContains(response, 'Знаю его, норм')
        self.assertNotContains(response, '<html')

    def test_candidate_receives_the_same_notice_for_both_votes(self):
        vote_url = reverse('reception:application_vote', args=[self.voting.pk])
        link = reverse('reception:application_detail', args=[self.voting.pk])
        for choice in ('for', 'against', 'abstain'):
            voter = User.objects.create_user(f'voter-{choice}')
            voter.groups.add(self.member.groups.get())
            self.client.force_login(voter)
            self.client.post(vote_url, {'vote': choice, 'comment': 'Комментарий к голосу'})

        notices = self.candidate.notifications.filter(notification_type='application')
        self.assertEqual(notices.count(), 2)
        for notice in notices:
            self.assertEqual(notice.title, '🗳️ Новый голос в вашей заявке')
            self.assertEqual(notice.link, link)
            self.assertEqual(
                notice.message, build_message_html('По вашей заявке поступил новый голос.', link)
            )

    def test_site_feed_shows_only_texts(self):
        ApplicationVote.objects.create(
            application=self.voting, voter=User.objects.create_user('Molchun'), vote='for'
        )
        ApplicationVote.objects.create(
            application=self.voting,
            voter=User.objects.create_user('Govorun'),
            vote='against',
            comment='Мало урона',
        )

        items = self.client.get(
            reverse('reception:application_detail', args=[self.voting.id]), {'modal': 1}
        ).context['items']

        self.assertEqual(
            [(item['author'].username, item['text']) for item in items], [('Govorun', 'Мало урона')]
        )

    def test_comment_saved_with_vote(self):
        self.client.post(
            reverse('reception:application_vote', args=[self.voting.id]),
            {'vote': 'against', 'comment': 'Был в ЧС'},
        )

        vote = self.voting.votes.get()
        self.assertEqual((vote.vote, vote.comment), ('against', 'Был в ЧС'))

    def test_candidate_sees_own_application_without_names(self):
        voter = User.objects.create_user('ZloyGolos')
        ApplicationVote.objects.create(
            application=self.voting, voter=voter, vote='against', comment='Нет'
        )
        self.client.force_login(self.candidate)

        # Содержимое заявки без каркаса: в списке «Онлайн» в меню имя голосовавшего есть всегда.
        response = self.client.get(
            reverse('reception:application_detail', args=[self.voting.id]), {'modal': 1}
        )

        self.assertContains(response, 'Против · 1')
        self.assertNotContains(response, 'ZloyGolos')
        self.assertEqual(
            self.client.post(
                reverse('reception:application_comment', args=[self.voting.id]), {'text': 'Я'}
            ).status_code,
            403,
        )


class ApplicationFormTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user('candidate', password='pass')
        self.client.force_login(self.user)

    def test_empty_profile_redirects_to_profile_edit(self):
        response = self.client.get(reverse('reception:application_form'), follow=True)

        # Раньше здесь был редирект на несуществующий /profile/edit/ и страница 404.
        self.assertRedirects(response, reverse('profile_edit'))
        self.assertContains(response, 'выберите класс персонажа и сохраните профиль')

    def test_only_plans_required_after_selecting_class(self):
        self.user.profile.player_class = 'mag'
        self.user.profile.save()
        url = reverse('reception:application_form')
        response = self.client.post(url, {})
        self.assertContains(response, 'Заявка не отправлена')
        self.assertFormError(
            response.context['form'],
            'development_plans',
            'Опишите планы на развитие персонажа на ближайшие два месяца.',
        )
        self.assertFalse(Application.objects.exists())
        response = self.client.post(url, {'development_plans': 'Качаться'})
        self.assertRedirects(response, reverse('reception:application_success'))

    def test_class_and_stats_taken_from_profile(self):
        profile = self.user.profile
        profile.player_class = 'mag'
        profile.save()
        self.user.gear_sets.filter(kind='pa').update(ma=15000)

        page = self.client.get(reverse('reception:application_form'))
        self.assertContains(page, 'Сет ПЗ')
        self.assertContains(page, 'Маг. атака')
        self.assertContains(page, '<dd>15000</dd>', html=True)
        self.assertNotContains(page, 'Физ. / маг. атака')
        self.assertContains(page, 'Изменить в профиле')

        response = self.client.post(
            reverse('reception:application_form'),
            {
                'development_plans': 'Качаться',
                'screenshot_pa': screenshot(),
            },
        )

        self.assertRedirects(response, reverse('reception:application_success'))
        application = Application.objects.get(user=self.user)
        self.assertEqual(application.player_class, 'Маг')
        self.assertTrue(application.screenshot_pa)

        # Снимок: смена класса в профиле не меняет уже поданную заявку.
        profile.player_class = 'var'
        profile.save()
        application.refresh_from_db()
        self.assertEqual(application.player_class, 'Маг')

    def test_filled_sets_allow_submission_without_screenshots(self):
        self.user.profile.player_class = 'mag'
        self.user.profile.save()
        self.user.gear_sets.update(hp=50000)
        url = reverse('reception:application_form')
        form = self.client.get(url).context['form']
        for name in ('screenshot_pa', 'screenshot_pz'):
            self.assertNotIn('required', str(form[name]))

        response = self.client.post(url, {'development_plans': 'Качаться'})
        self.assertRedirects(response, reverse('reception:application_success'))
        application = Application.objects.get(user=self.user)
        self.assertFalse(application.screenshot_pa)
        self.assertFalse(application.screenshot_pz)

    def test_invalid_application_explains_errors(self):
        self.user.profile.player_class = 'mag'
        self.user.profile.save()
        response = self.client.post(
            reverse('reception:application_form'),
            {'development_plans': '   ', 'screenshot_pz': SimpleUploadedFile('bad.png', b'bad')},
        )
        self.assertContains(response, 'Заявка не отправлена')
        self.assertContains(response, 'Опишите планы на развитие персонажа')
        self.assertContains(response, 'Скриншот сета ПЗ — ')
        self.assertContains(response, response.context['form'].errors['screenshot_pz'][0])
        self.assertFalse(Application.objects.exists())
