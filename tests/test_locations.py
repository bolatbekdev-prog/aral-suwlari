"""Offline map parsing and bounded short-link expansion regression tests."""

import asyncio
import unittest
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch

import httpx

from locations import MAX_REDIRECTS, parse_location, resolve_location, yandex_url


class LocationParsingTests(unittest.TestCase):
    def test_coordinate_pairs(self):
        for text, expected in [
            ("42.4601, 59.6176", (42.4601, 59.6176)),
            (" -33.8569 ; 151.2152 ", (-33.8569, 151.2152)),
            ("+42.4601, +59.6176", (42.4601, 59.6176)),
            ("0,0", (0.0, 0.0)), ("90,-180", (90.0, -180.0)),
        ]:
            with self.subTest(text=text):
                self.assertEqual(parse_location(text), expected)

    def test_invalid_or_ambiguous_values_are_rejected(self):
        for text in ("", "901234567", "+998901234567", "42.46", "91,59", "42,181",
                     "nan,59", "inf,59", "1e3,59", "42,59,10", "Home 42,59",
                     "Nukus, Doslıq kóshesi", "9" * 300 + ",0"):
            with self.subTest(text=text):
                self.assertIsNone(parse_location(text))

    def test_yandex_opens_selected_coordinate_search(self):
        params = parse_qs(urlsplit(yandex_url(-33.85, 151.22)).query)
        self.assertEqual(params["text"], ["-33.8500000, 151.2200000"])
        self.assertEqual(params["ll"], ["151.2200000,-33.8500000"])
        self.assertEqual(parse_location("https://yandex.uz/navi/?ll=1,2&whatshere%5Bpoint%5D=151.22,-33.85"),
                         (-33.85, 151.22))

    def test_yandex_pin_route_and_generated_link(self):
        for url in (
            yandex_url(-33.85, 151.22),
            "https://yandex.ru/maps/?ll=59,42&whatshere%5Bpoint%5D=151.22,-33.85",
            "https://yandex.uz/maps/?pt=151.22,-33.85,pm2rdm",
            "https://yandex.com/maps/?rtext=42,59~-33.85,151.22",
            "https://yandex.uz/maps/?text=-33.85,151.22",
        ):
            self.assertEqual(parse_location(url), (-33.85, 151.22))
        for url in ("https://yandex.ru/maps/?ll=59,42", "https://yandex.uz/maps/?pt=42,95",
                    "https://yandex.uz/maps/?rtext=42,59~", "https://yandex.uz/maps/?pt=10,20~30,40",
                    "https://yandex.uz.example.com/maps/?pt=59,42", yandex_url(None, None, "Nókis, A&B 7")):
            self.assertIsNone(parse_location(url))

    def test_google_search_and_legacy_links(self):
        links = (
            "https://www.google.com/maps/search/?api=1&query=42.4601%2C59.6176",
            "https://maps.google.com/?q=42.4601,59.6176",
            "https://google.com/maps?q=loc:42.4601,59.6176",
            "https://www.google.com/maps/search/42.4601,+59.6176/",
            "https://www.google.com/maps/place/42.4601,59.6176/",
            "Delivery point\nhttps://maps.google.com/?q=42.4601,59.6176",
        )
        for link in links:
            with self.subTest(link=link):
                self.assertEqual(parse_location(link), (42.4601, 59.6176))

    def test_google_pin_wins_over_camera_coordinates(self):
        self.assertEqual(parse_location(
            "https://www.google.com/maps/place/Home/@41.1,58.2,17z/"
            "data=!4m6!3m5!1s0x0:0x1!8m2!3d42.4601!4d59.6176!16sabc"
        ), (42.4601, 59.6176))

    def test_directions_use_only_explicit_destination(self):
        self.assertEqual(parse_location(
            "https://www.google.com/maps/dir/?api=1&origin=41,58&destination=42.4601,59.6176"
        ), (42.4601, 59.6176))
        self.assertEqual(parse_location(
            "https://maps.google.com/?saddr=41,58&daddr=42.4601,59.6176"
        ), (42.4601, 59.6176))
        self.assertIsNone(parse_location(
            "https://www.google.com/maps/dir/Home/Work/@41,58,15z/data=!3d41!4d58!3d42!4d59"
        ))

    def test_viewports_and_opaque_ids_are_not_delivery_pins(self):
        for link in (
            "https://www.google.com/maps/@42.4601,59.6176,15z",
            "https://www.google.com/maps/@?api=1&map_action=map&center=42.4601,59.6176",
            "https://www.google.com/maps/@?api=1&map_action=pano&viewpoint=42.4601,59.6176",
            "https://www.google.com/maps/search/?api=1&query=Home&center=42.4601,59.6176",
            "https://www.google.com/maps/search/?api=1&query=42,59&query_place_id=opaque-id",
            "https://www.google.com/maps/dir/?api=1&origin=42,59&destination=Home",
            "https://maps.apple.com/?ll=42.4601,59.6176",
            "https://maps.apple.com/frame?center=42.4601,59.6176",
            "https://maps.apple.com/search?query=Home&center=42.4601,59.6176",
            "https://maps.apple.com/place?place-id=opaque-id",
        ):
            with self.subTest(link=link):
                self.assertIsNone(parse_location(link))

    def test_apple_modern_and_legacy_pins(self):
        for link in (
            "https://maps.apple.com/place?coordinate=42.4601,59.6176&name=Home",
            "https://maps.apple.com/directions?source=41,58&destination=42.4601,59.6176",
            "https://maps.apple.com/?q=42.4601,59.6176",
            "http://maps.apple.com/?q=Dropped%20Pin&ll=42.4601,59.6176",
            "https://maps.apple.com/?saddr=41,58&daddr=42.4601,59.6176",
        ):
            with self.subTest(link=link):
                self.assertEqual(parse_location(link), (42.4601, 59.6176))

    def test_spoofed_hosts_credentials_and_ambiguous_inputs(self):
        for link in (
            "https://evil.example/maps?q=42,59",
            "https://google.com.evil.example/maps?q=42,59",
            "https://www.google.com@evil.example/maps?q=42,59",
            "https://evil.example@www.google.com/maps?q=42,59",
            "https://www.google.com:999/maps?q=42,59",
            "https://www.google.com:bad/maps?q=42,59",
            "https://www.google.com/search?q=42,59",
            "https://www.google.com/maps?q=42,59&q=41,58",
            "https://maps.google.com/?q=42,59 https://maps.google.com/?q=41,58",
            "https://www.google.com/maps/place/Home/data=!3d42!4d59!3d41!4d58",
            "https://[invalid/maps?q=42,59",
        ):
            with self.subTest(link=link):
                self.assertIsNone(parse_location(link))


class ShortLocationTests(unittest.IsolatedAsyncioTestCase):
    async def resolve_with_transport(self, text, handler):
        client_class = httpx.AsyncClient
        with patch("locations.httpx.AsyncClient", side_effect=lambda **kwargs: client_class(
            transport=httpx.MockTransport(handler), **kwargs
        )):
            return await resolve_location(text)

    async def test_coordinates_and_full_links_never_need_network(self):
        with patch("locations.httpx.AsyncClient", side_effect=AssertionError("Unexpected network")):
            self.assertEqual(await resolve_location("42,59"), (42.0, 59.0))
            self.assertEqual(await resolve_location("https://maps.google.com/?q=42,59"), (42.0, 59.0))
            self.assertIsNone(await resolve_location("https://evil.example/maps?q=42,59"))
            self.assertIsNone(await resolve_location("https://google.com/maps/place/Unknown"))

    async def test_yandex_shared_link_follows_redirect_to_explicit_pin(self):
        result = await self.resolve_with_transport("https://yandex.uz/maps/-/example", lambda request:
            httpx.Response(302, headers={"location": "https://yandex.ru/maps/10335/nukus/?whatshere[point]=59.61,42.46"}))
        self.assertEqual(result, (42.46, 59.61))

    async def test_google_short_link_uses_target_not_camera(self):
        requests = []

        def handler(request):
            requests.append(str(request.url))
            return httpx.Response(302, headers={"location":
                "https://www.google.com/maps/place/Home/@41,58,17z/data=!3d42.46!4d59.61"})

        self.assertEqual(await self.resolve_with_transport(
            "https://maps.app.goo.gl/Example", handler
        ), (42.46, 59.61))
        self.assertEqual(requests, ["https://maps.app.goo.gl/Example"])

    async def test_legacy_google_and_apple_short_links(self):
        for source in ("https://goo.gl/maps/Example", "https://maps.apple/Example",
                       "https://anchor.maps.apple/Example"):
            with self.subTest(source=source):
                result = await self.resolve_with_transport(source, lambda request: httpx.Response(
                    301, headers={"location": "https://maps.apple.com/place?coordinate=42,59"}
                ))
                self.assertEqual(result, (42.0, 59.0))

    async def test_relative_redirects_work_within_allowlist(self):
        calls = []

        def handler(request):
            calls.append(request.url.path)
            target = "/Second" if len(calls) == 1 else "https://maps.google.com/?q=42,59"
            return httpx.Response(302, headers={"location": target})

        self.assertEqual(await self.resolve_with_transport(
            "https://maps.app.goo.gl/First", handler
        ), (42.0, 59.0))
        self.assertEqual(calls, ["/First", "/Second"])

    async def test_unsafe_redirect_is_never_requested(self):
        for target in ("http://127.0.0.1/private", "https://127.0.0.1/private",
                       "https://maps.google.com.evil.example/?q=42,59",
                       "https://user@maps.google.com/?q=42,59",
                       "https://google.com/url?q=http://localhost/",
                       "http://maps.google.com/?q=42,59", "file:///etc/passwd"):
            calls = []

            def handler(request):
                calls.append(str(request.url))
                return httpx.Response(302, headers={"location": target})

            with self.subTest(target=target):
                self.assertIsNone(await self.resolve_with_transport("https://maps.app.goo.gl/First", handler))
                self.assertEqual(len(calls), 1)

    async def test_redirect_count_and_cycles_are_bounded(self):
        calls = []

        def handler(request):
            calls.append(str(request.url))
            return httpx.Response(302, headers={"location": f"/Next{len(calls)}"})

        self.assertIsNone(await self.resolve_with_transport("https://maps.app.goo.gl/First", handler))
        self.assertLessEqual(len(calls), MAX_REDIRECTS + 1)
        calls.clear()

        def cycle(request):
            calls.append(str(request.url))
            return httpx.Response(302, headers={"location": "/First"})

        self.assertIsNone(await self.resolve_with_transport("https://maps.app.goo.gl/First", cycle))
        self.assertEqual(len(calls), 1)

    async def test_unresolvable_or_failed_links_return_none(self):
        for status in (200, 404, 500, 302):
            with self.subTest(status=status):
                self.assertIsNone(await self.resolve_with_transport(
                    "https://maps.app.goo.gl/Example", lambda request: httpx.Response(status)
                ))

        def failure(request):
            raise httpx.ConnectError("Network unavailable")

        self.assertIsNone(await self.resolve_with_transport("https://maps.app.goo.gl/Example", failure))

    async def test_total_timeout(self):
        async def slow(request):
            await asyncio.sleep(1)
            return httpx.Response(200)

        with patch("locations.RESOLVE_TIMEOUT", 0.01):
            self.assertIsNone(await self.resolve_with_transport("https://maps.app.goo.gl/Example", slow))

    async def test_response_bodies_are_never_read(self):
        class UnreadBody(httpx.AsyncByteStream):
            async def __aiter__(self):
                raise AssertionError("Short-link resolver must not download response bodies")
                yield b""  # pragma: no cover -- defines the async iterator protocol.

        def handler(request):
            return httpx.Response(200, stream=UnreadBody())

        self.assertIsNone(await self.resolve_with_transport("https://maps.app.goo.gl/Example", handler))


if __name__ == "__main__":
    unittest.main()
