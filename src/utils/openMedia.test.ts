import assert from 'node:assert/strict';
import test from 'node:test';
import {
  cleanOpenMediaQuery,
  isSafeOpenMediaUrl,
  normalizeOpenMediaUrl,
  pickBestNasaImageUrl,
  pickBestNasaVideoUrl,
  pickBestPixabayVideoUrl,
  rankOpenMediaVideosFirst,
  stripHtmlTags,
  type OpenMediaItem,
} from './openMedia.ts';

test('normalizeOpenMediaUrl upgrades allowed http:// NASA/Wikimedia URLs to https:// and blocks others', () => {
  assert.equal(
    normalizeOpenMediaUrl('http://images-assets.nasa.gov/video/a/a~small.mp4'),
    'https://images-assets.nasa.gov/video/a/a~small.mp4'
  );
  assert.equal(
    normalizeOpenMediaUrl('http://upload.wikimedia.org/wikipedia/commons/a/a.webm'),
    'https://upload.wikimedia.org/wikipedia/commons/a/a.webm'
  );
  assert.equal(
    normalizeOpenMediaUrl('http://cdn.pixabay.com/video/2024/01/clip.mp4'),
    'https://cdn.pixabay.com/video/2024/01/clip.mp4'
  );
  assert.equal(normalizeOpenMediaUrl('http://evil.example.com/a.mp4'), '');
  assert.equal(normalizeOpenMediaUrl('javascript:alert(1)'), '');
});

test('isSafeOpenMediaUrl allows NASA, Wikimedia, Pixabay, Pexels, and Freesound HTTPS hosts only', () => {
  assert.equal(isSafeOpenMediaUrl('https://images-assets.nasa.gov/video/a/a~large.mp4'), true);
  assert.equal(isSafeOpenMediaUrl('https://upload.wikimedia.org/wikipedia/commons/a/a.webm'), true);
  assert.equal(isSafeOpenMediaUrl('https://cdn.pixabay.com/video/2024/01/clip.mp4'), true);
  assert.equal(isSafeOpenMediaUrl('https://videos.pexels.com/video-files/123/hd.mp4'), true);
  assert.equal(isSafeOpenMediaUrl('https://cdn.freesound.org/previews/1/1-hq.mp3'), true);
  assert.equal(isSafeOpenMediaUrl('http://images-assets.nasa.gov/video/a/a~medium.mp4'), false);
  assert.equal(isSafeOpenMediaUrl('https://evil.example.com/clip.mp4'), false);
  assert.equal(isSafeOpenMediaUrl('javascript:alert(1)'), false);
});

test('rankOpenMediaVideosFirst enforces NASA video -> Wikimedia video -> Pixabay video -> images', () => {
  const mixed: OpenMediaItem[] = [
    {
      id: 'pi',
      title: 'Pixabay img',
      description: '',
      source: 'pixabay',
      mediaType: 'image',
      url: 'https://pixabay.com/get/sample.jpg',
      thumbnailUrl: '',
      license: 'Pixabay License',
    },
    {
      id: 'wi',
      title: 'Wiki img',
      description: '',
      source: 'wikimedia',
      mediaType: 'image',
      url: 'https://upload.wikimedia.org/wikipedia/commons/1/img.jpg',
      thumbnailUrl: '',
      license: 'CC0',
    },
    {
      id: 'ni',
      title: 'NASA img',
      description: '',
      source: 'nasa',
      mediaType: 'image',
      url: 'https://images-assets.nasa.gov/image/1/1~large.jpg',
      thumbnailUrl: '',
      license: 'Public Domain',
    },
    {
      id: 'pv',
      title: 'Pixabay vid',
      description: '',
      source: 'pixabay',
      mediaType: 'video',
      url: 'https://cdn.pixabay.com/video/2024/01/p.mp4',
      thumbnailUrl: '',
      license: 'Pixabay License',
    },
    {
      id: 'wv',
      title: 'Wiki vid',
      description: '',
      source: 'wikimedia',
      mediaType: 'video',
      url: 'https://upload.wikimedia.org/wikipedia/commons/1/vid.webm',
      thumbnailUrl: '',
      license: 'CC-BY',
    },
    {
      id: 'nv',
      title: 'NASA vid',
      description: '',
      source: 'nasa',
      mediaType: 'video',
      url: 'https://images-assets.nasa.gov/video/1/1~medium.mp4',
      thumbnailUrl: '',
      license: 'Public Domain',
    },
    {
      id: 'dup',
      title: 'Duplicate NASA vid',
      description: '',
      source: 'nasa',
      mediaType: 'video',
      url: 'https://images-assets.nasa.gov/video/1/1~medium.mp4',
      thumbnailUrl: '',
      license: 'Public Domain',
    },
    {
      id: 'unsafe',
      title: 'Unsafe',
      description: '',
      source: 'nasa',
      mediaType: 'video',
      url: 'https://attacker.example/fake.mp4',
      thumbnailUrl: '',
      license: 'None',
    },
    {
      id: 'pxv',
      title: 'Pexels HD vid',
      description: '',
      source: 'pexels',
      mediaType: 'video',
      url: 'https://videos.pexels.com/video-files/999/clip.mp4',
      thumbnailUrl: '',
      license: 'Pexels License',
    },
    {
      id: 'pxi',
      title: 'Pexels photo',
      description: '',
      source: 'pexels',
      mediaType: 'image',
      url: 'https://images.pexels.com/photos/999/photo.jpeg',
      thumbnailUrl: '',
      license: 'Pexels License',
    },
  ];

  const ranked = rankOpenMediaVideosFirst(mixed);
  assert.deepEqual(
    ranked.map((r) => r.id),
    ['nv', 'wv', 'pv', 'pxv', 'ni', 'wi', 'pi', 'pxi']
  );
});

test('pickBestPixabayVideoUrl prefers large HD tier and upgrades http://', () => {
  assert.equal(
    pickBestPixabayVideoUrl({
      small: { url: 'http://cdn.pixabay.com/video/s.mp4' },
      medium: { url: 'http://cdn.pixabay.com/video/m.mp4' },
      large: { url: 'http://cdn.pixabay.com/video/l.mp4' },
    }),
    'https://cdn.pixabay.com/video/l.mp4'
  );
  assert.equal(pickBestPixabayVideoUrl({ medium: { url: 'https://evil.example/m.mp4' } }), '');
});

test('pickBestNasaVideoUrl prefers large/medium mp4 renditions and upgrades http://', () => {
  const urls = [
    'http://images-assets.nasa.gov/video/apollo/apollo~orig.mp4',
    'http://images-assets.nasa.gov/video/apollo/apollo~medium.mp4',
    'http://images-assets.nasa.gov/video/apollo/apollo~large.mp4',
    'http://images-assets.nasa.gov/video/apollo/apollo~thumb.jpg',
  ];
  assert.equal(
    pickBestNasaVideoUrl(urls),
    'https://images-assets.nasa.gov/video/apollo/apollo~large.mp4'
  );
  assert.equal(
    pickBestNasaImageUrl(
      ['http://images-assets.nasa.gov/image/earth/earth~medium.jpg', 'http://images-assets.nasa.gov/image/earth/earth~large.jpg'],
      ''
    ),
    'https://images-assets.nasa.gov/image/earth/earth~large.jpg'
  );
});

test('cleanOpenMediaQuery and stripHtmlTags sanitize untrusted text', () => {
  assert.equal(cleanOpenMediaQuery('  Apollo 11!! <launch>   rocket '), 'Apollo 11 launch rocket');
  assert.equal(stripHtmlTags('<p>Hello <b>world</b></p>\n  clip'), 'Hello world clip');
});
