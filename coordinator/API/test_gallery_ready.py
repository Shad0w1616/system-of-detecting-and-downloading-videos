from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.test import TestCase, override_settings

from .test_playback import PlaybackTests
from .models import Item
from .video_views import verified_videos


class GalleryReadyTests(TestCase):
    # Inherit only the existing fixture, not the entire playback test suite.
    setUp = PlaybackTests.setUp
    def test_filter_precedes_pagination_and_html_has_no_client_side_removal(self):
        self.client.force_login(self.user)
        for identifier in range(1, 36):
            Item.objects.create(job=self.job, chunk=self.item.chunk, worker=self.worker,
                external_id=identifier, status='completed', file_info={'size': 10})
        with patch('API.video_views.verified_videos', wraps=verified_videos), patch(
                'API.video_views.stored_video_exists', side_effect=lambda candidate: candidate[0].external_id % 2 == 0):
            response = self.client.get('/videos/')
        self.assertEqual(response.context['page'].paginator.count, 18)
        self.assertEqual(response.context['unavailable_count'], 18)
        self.assertNotContains(response, 'data-video-check=')
        self.assertNotContains(response, 'API/playback.js')
        self.assertContains(response, 'data-gallery-grid')
        self.assertContains(response, '/thumbnail/')

    def test_thumbnail_is_cached_and_requires_session_permission(self):
        url = f'/jobs/{self.job.pk}/items/0/thumbnail/'
        self.assertEqual(self.client.get(url).status_code, 302)
        self.client.force_login(self.user)
        self.worker.playback = {'port': 8098}
        self.worker.save()
        def generate(item, worker, destination):
            destination.write_bytes(b'cached-frame')
        with TemporaryDirectory() as directory, override_settings(BASE_DIR=Path(directory) / 'coordinator'), patch(
                'API.thumbnails.build_thumbnail', side_effect=generate) as build:
            for _ in range(2):
                response = self.client.get(url)
                self.assertEqual(response['Content-Type'], 'image/jpeg')
                self.assertEqual(b''.join(response.streaming_content), b'cached-frame')
            self.assertEqual(build.call_count, 1)
        self.user.user_permissions.clear()
        self.assertEqual(self.client.get(url).status_code, 403)
