from django.contrib.auth.models import Group, User
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from core.roles import GUILD_GROUP
from messaging.models import ContactBlock
from .models import Profile


@override_settings(SECURE_SSL_REDIRECT=False)
class ArenaSearchTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.group = Group.objects.get_or_create(name=GUILD_GROUP)[0]
        cls.viewer = User.objects.create_user('Искра')
        cls.partner = User.objects.create_user('Вереск')
        cls.viewer.groups.add(cls.group)
        cls.partner.groups.add(cls.group)

    def setUp(self):
        self.client.force_login(self.viewer)
        self.url = reverse('arena_list')
        self.preference = reverse('arena_preference')

    def listed_ids(self):
        return {user.pk for user in self.client.get(self.url).context['page']}

    def test_opt_in_and_out_only_change_own_profile(self):
        self.assertContains(self.client.get(self.url), 'Пока никто не ищет команду')
        self.assertContains(
            self.client.get(reverse('profile_view', args=[self.viewer.username])), self.preference
        )
        self.assertNotContains(
            self.client.get(reverse('profile_view', args=[self.partner.username])), self.preference
        )
        response = self.client.post(
            self.preference, {'looking_for_arena': 'on', 'user_id': self.partner.pk}
        )
        self.assertRedirects(response, self.url)
        self.assertEqual(self.listed_ids(), {self.viewer.pk})
        self.assertNotContains(
            self.client.get(self.url), reverse('messaging:compose', args=[self.viewer.pk])
        )
        self.client.post(self.preference)
        self.assertEqual(self.listed_ids(), set())

    def test_page_and_preference_require_membership_and_post_requires_csrf(self):
        self.assertEqual(Client().get(self.url).status_code, 302)
        self.assertEqual(self.client.get(self.preference).status_code, 405)
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.viewer)
        self.assertEqual(csrf_client.post(self.preference).status_code, 403)
        self.viewer.groups.clear()
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(
            self.client.post(self.preference, {'looking_for_arena': 'on'}).status_code, 403
        )
        self.assertNotContains(
            self.client.get(reverse('profile_view', args=[self.viewer.username])), self.preference
        )
        self.viewer.is_superuser = True
        self.viewer.save(update_fields=['is_superuser'])
        self.client.post(self.preference, {'looking_for_arena': 'on'})
        self.assertEqual(self.listed_ids(), {self.viewer.pk})

    def test_membership_activity_and_mutual_blocks_limit_visibility(self):
        Profile.objects.filter(user=self.partner).update(looking_for_arena=True)
        self.assertEqual(self.listed_ids(), {self.partner.pk})
        for blocker, blocked in [(self.viewer, self.partner), (self.partner, self.viewer)]:
            block = ContactBlock.objects.create(blocker=blocker, blocked=blocked)
            self.assertEqual(self.listed_ids(), set())
            block.delete()
        self.partner.groups.clear()
        self.assertEqual(self.listed_ids(), set())
        self.partner.groups.add(self.group)
        self.partner.is_active = False
        self.partner.save(update_fields=['is_active'])
        self.assertEqual(self.listed_ids(), set())

    def test_card_uses_current_main_set_and_links_to_the_recipient(self):
        Profile.objects.filter(user=self.partner).update(
            looking_for_arena=True, player_class='mag', main_set='pz'
        )
        self.partner.gear_sets.filter(kind='pz').update(ma=12345, fa=98765)
        self.partner.gear_sets.filter(kind='pa').update(ma=54321)
        response = self.client.get(self.url)
        self.assertContains(response, 'Маг. атака')
        self.assertContains(response, '12345')
        self.assertNotContains(response, '98765')
        self.assertNotContains(response, '54321')
        self.assertContains(response, reverse('messaging:compose', args=[self.partner.pk]))
        Profile.objects.filter(user=self.partner).update(main_set='pa')
        self.assertContains(self.client.get(self.url), '54321')
        self.partner.gear_sets.filter(kind='pa').delete()
        self.assertContains(
            self.client.get(self.url), 'Характеристики основного сета пока не заполнены'
        )
