"""Replay a synthetic preview using the live-verified Web envelope without media or account data."""

import pytest

from notebooklm import ImmersiveShow
from tests.integration.conftest import skip_no_cassettes
from tests.vcr_config import notebooklm_vcr

from ._vcr_helpers import vcr_client

pytestmark = [pytest.mark.vcr, skip_no_cassettes]


@notebooklm_vcr.use_cassette("immersive_preview.yaml")
@pytest.mark.asyncio
async def test_immersive_preview_replay() -> None:
    async with vcr_client() as client:
        clip = await client.artifacts.generate_immersive_preview(
            "SCRUBBED_NB_001", ImmersiveShow("", "Seeds"), ["SCRUBBED_SRC_001"], "en"
        )
    assert clip.audio == b"ID3"
    assert clip.mime_type == "audio/mpeg"
    assert clip.duration_seconds == 2
