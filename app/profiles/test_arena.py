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

    def listed_ids(self, **filters):
        return {user.pk for user in self.client.get(self.url, filters).context['page']}

    def test_opt_in_and_out_only_change_own_profile(self):
        self.assertContains(self.client.get(self.url), 'Пока никто не ищет команду')
        self.assertContains(self.client.get(self.url), self.preference)
        self.assertNotContains(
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

    def test_filters_use_only_the_main_set_and_include_threshold_values(self):
        Profile.objects.filter(user=self.partner).update(looking_for_arena=True, main_set='pz')
        self.partner.gear_sets.filter(kind='pz').update(pa=30, pz=45)
        self.partner.gear_sets.filter(kind='pa').update(pa=80, pz=10)
        self.assertEqual(self.listed_ids(q='еРе', min_pa=30, min_pz=45), {self.partner.pk})
        self.assertEqual(self.listed_ids(min_pz=45), {self.partner.pk})
        self.assertEqual(self.listed_ids(min_pa=31), set())
        self.assertEqual(self.listed_ids(min_pa=80, min_pz=45), set())
        self.assertEqual(self.listed_ids(q='.'), set())
        self.assertEqual(self.listed_ids(q='Иск'), set())
        Profile.objects.filter(user=self.partner).update(main_set='pa')
        self.assertEqual(self.listed_ids(min_pa=80), {self.partner.pk})
        self.assertEqual(self.listed_ids(min_pz=45), set())
        self.partner.gear_sets.filter(kind='pa').delete()
        self.assertEqual(self.listed_ids(), {self.partner.pk})
        self.assertEqual(self.listed_ids(min_pa=0), set())

    def test_invalid_threshold_reports_an_error_and_excludes_players(self):
        Profile.objects.filter(user=self.partner).update(looking_for_arena=True)
        for value in ('-1', 'abc', '999999999999999'):
            response = self.client.get(self.url, {'min_pz': value})
            self.assertIn('min_pz', response.context['form'].errors)
            self.assertFalse(response.context['page'])

    def test_classes_combine_with_name_and_main_set_thresholds(self):
        Profile.objects.filter(user=self.partner).update(looking_for_arena=True, player_class='mag')
        Profile.objects.filter(user=self.viewer).update(looking_for_arena=True, player_class='var')
        self.partner.gear_sets.filter(kind='pa').update(pa=42, hp=105000)
        self.assertEqual(self.listed_ids(classes=['mag', 'var']), {self.partner.pk, self.viewer.pk})
        self.assertEqual(self.listed_ids(classes=['var'], q='ере'), set())
        response = self.client.get(self.url, {'classes': ['var', 'mag'], 'min_pa': 42})
        self.assertEqual([p.pk for p in response.context['page']], [self.partner.pk])
        self.assertContains(response, 'Арена Авроры')
        self.assertContains(response, '<dt title="Здоровье">ХП</dt><dd>105000</dd>', html=True)
        self.assertIn(
            'classes', self.client.get(self.url, {'classes': ['unknown']}).context['form'].errors
        )

    def test_search_filters_survive_paging_and_saving_the_checkbox(self):
        for n in range(25):
            user = User.objects.create_user(f'Арена{n:02d}')
            user.groups.add(self.group)
            Profile.objects.filter(user=user).update(looking_for_arena=True)
        filters = {'q': 'рена', 'min_pa': 0, 'min_pz': 0}
        first = self.client.get(self.url, filters)
        next_url = reverse('arena_list', query={**filters, 'page': 2})
        self.assertContains(first, next_url.removeprefix(self.url).replace('&', '&amp;'))
        self.assertEqual(
            [p.username for p in self.client.get(next_url).context['page']], ['Арена24']
        )
        saved = self.client.post(
            reverse('arena_preference', query=filters), {'looking_for_arena': 'on'}
        )
        self.assertRedirects(saved, reverse('arena_list', query=filters))
        self.assertTrue(Profile.objects.get(user=self.viewer).looking_for_arena)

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
        self.partner.gear_sets.filter(kind='pz').update(hp=12345, ma=98765)
        self.partner.gear_sets.filter(kind='pa').update(hp=54321)
        response = self.client.get(self.url)
        self.assertNotContains(response, 'Все характеристики')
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
