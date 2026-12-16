"""Link previews (Open Graph) and Google Analytics."""
import os

import pytest

from core.config import _ga_measurement_id

PUBLIC_PAGES = ['/', '/login', '/register']


@pytest.fixture
def ga(app):
    app.config['GA_MEASUREMENT_ID'] = 'G-TEST1234'
    yield
    app.config['GA_MEASUREMENT_ID'] = ''


def test_link_preview_tags_on_public_pages(client):
    for path in PUBLIC_PAGES:
        html = client.get(path, base_url='https://cellvault.example').get_data(as_text=True)
        assert html.count('property="og:title"') == 1, path
        assert 'content="https://cellvault.example/static/images/og-image.png' in html, path
        assert 'name="twitter:card" content="summary_large_image"' in html, path


def test_preview_image_is_served(client):
    assert client.get('/static/images/og-image.png').status_code == 200


def test_analytics_off_without_id(client):
    assert 'googletagmanager.com/gtag' not in client.get('/').get_data(as_text=True)


def test_analytics_on_public_pages(client, ga):
    for path in PUBLIC_PAGES:
        assert 'googletagmanager.com/gtag/js?id=G-TEST1234' in client.get(path).get_data(as_text=True), path


def test_no_analytics_for_signed_in_users(client, ga, helpers):
    helpers.sign_in(client, helpers.user())
    response = client.get('/dashboard')
    assert response.status_code == 200
    assert 'googletagmanager.com/gtag' not in response.get_data(as_text=True)


@pytest.mark.parametrize('value, expected', [
    ('G-AB12CD34', 'G-AB12CD34'), (' g-ab12cd34 ', 'G-AB12CD34'),
    ('UA-1234-1', ''), ('G-1"><script>', ''), ('', ''),
])
def test_measurement_id_is_validated(monkeypatch, value, expected):
    monkeypatch.setenv('GA_MEASUREMENT_ID', value)
    assert _ga_measurement_id() == expected
