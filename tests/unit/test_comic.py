"""Web and Android comic wire contracts from the December 2026 live runs."""

import pytest

from notebooklm import ComicLength, ComicStyle
from notebooklm._artifact.comics import comic_download_url
from notebooklm._artifact.creation_normalized import NormalizedComic
from notebooklm._web.params.artifacts import build_comic_artifact_params, build_revise_comic_params
from notebooklm._web.rows.artifacts import decode_artifact
from notebooklm.exceptions import ArtifactDownloadError, ValidationError
from notebooklm.types import Artifact, ArtifactType


def test_web_comic_create_and_decode():
    params = build_comic_artifact_params(
        "nb",
        ["src"],
        language="en",
        instructions="Pip",
        style=ComicStyle.WATERCOLOR,
        length=ComicLength.ONE_PAGE,
        portrait=True,
    )
    row = params[2]
    assert row[:4] == [None, None, 12, [[["src"]]]]
    assert row[4:38] == [None] * 34
    assert row[38] == [["Pip", "en", 1, None, None, None, True, 1, None], ""]
    row[0] = "art"
    row[4] = 3
    row[38].extend(
        [[[["https://example.org/image", 1512, 2688], "desc", "text"]], "https://example.org/pdf"]
    )
    item = decode_artifact(Artifact, row)
    assert item.kind == ArtifactType.COMIC and item.generation_prompt == "Pip"
    assert item.comic_pages[0].height == 2688
    assert comic_download_url(item.url, item.comic_pages, "pdf") == "https://example.org/pdf"
    assert comic_download_url(item.url, item.comic_pages, "png:0") == "https://example.org/image"
    with pytest.raises(ValidationError):
        comic_download_url(item.url, item.comic_pages, "png:1")
    with pytest.raises(ArtifactDownloadError):
        comic_download_url(None, (), "pdf")


def test_comic_defaults_and_revision():
    row = build_comic_artifact_params(
        "nb", ["s"], language="fr", instructions=None, style=None, length=None, portrait=False
    )[2]
    assert row[38][0] == [None, "fr", 6, None, None, None, False, 2, None]
    params = build_revise_comic_params("art", 0, "add leaves")
    assert params[1:] == ["art", [[[0, "add leaves"]]]]
    assert params[0][4] == [[1, 25, 4, 8, 10, 14, 2, 3, 6]]


def test_android_comic_round_trip():
    pytest.importorskip("google.protobuf")
    from notebooklm._android.artifact_creation import build_normalized_create_artifact_plan
    from notebooklm._android.artifact_proto import ARTIFACT_WIRE_PROTO as wire
    from notebooklm._android.codecs.artifacts import decode_artifact as decode_android

    plan = build_normalized_create_artifact_plan(
        NormalizedComic("nb", ("src",), "en", "seed", 1, 1, True)
    )
    row = plan.request.artifact
    assert row.type == 12
    projection = wire.WireComicProjection.FromString(row.SerializeToString())
    assert projection.DESCRIPTOR.fields_by_name["comic"].number == 39
    assert projection.comic.options.portrait
    projection.comic.pdf_url = "https://example.org/pdf"
    page = projection.comic.pages.add()
    page.image.url = "https://example.org/page"
    page.image.width = 756
    row.artifact_id = "id"
    row.status = 3
    row.MergeFromString(projection.SerializeToString())
    art = decode_android(row, method_id="GetArtifact")
    assert art.kind == ArtifactType.COMIC and art.url == projection.comic.pdf_url
    assert art.comic_pages[0].width == 756 and art.generation_prompt == "seed"


@pytest.mark.parametrize("representation", ["png:-1", "png:", "png:2.5", "jpeg"])
def test_invalid_comic_representation(representation):
    with pytest.raises(ValidationError):
        comic_download_url("https://example.org/pdf", (), representation)


def test_sparse_pages_preserve_indices():
    row = (
        ["art", "title", 12, None, 3]
        + [None] * 33
        + [[None, None, [None, [["https://example.org/second", 1, 1]]]]]
    )
    pages = decode_artifact(Artifact, row).comic_pages
    with pytest.raises(ArtifactDownloadError):
        comic_download_url("https://example.org/pdf", pages, "png:0")
    assert comic_download_url(None, pages, "png:1") == "https://example.org/second"


@pytest.mark.asyncio
@pytest.mark.parametrize("identity,kind", [("original", 12), ("new", 1)])
async def test_revision_requires_new_comic(identity, kind):
    from unittest.mock import AsyncMock

    from notebooklm._web.artifact.generation import ArtifactGenerationService
    from notebooklm.exceptions import DecodingError

    rpc = AsyncMock()
    rpc.rpc_call.return_value = [[identity, "title", kind, None, 1]]
    service = ArtifactGenerationService(rpc=rpc, notebooks=AsyncMock(), note_service=AsyncMock())
    with pytest.raises(DecodingError) as raised:
        await service.revise_slide("nb", "original", 0, "redraw", comic=True)
    assert raised.value.unconfirmed
    rpc.rpc_call.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("page,fmt", [(None, "pdf"), (0, "png:0")])
async def test_comic_download_releases_backend_on_failure(page, fmt):
    from unittest.mock import AsyncMock, MagicMock

    from notebooklm._artifacts import ArtifactsAPI

    api = MagicMock()
    api._download_per_kind = AsyncMock(side_effect=ArtifactDownloadError("comic"))
    with pytest.raises(ArtifactDownloadError) as exc:
        await ArtifactsAPI.download_comic(api, "nb", "out", "art", page_index=page)
    assert api._download_per_kind.await_args.args[0].output_format == fmt
    frame = next(entry.frame for entry in exc.traceback if entry.name == "download_comic")
    assert "self" not in frame.f_locals


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kind,complete,index",
    [(ArtifactType.AUDIO, True, 0), (ArtifactType.COMIC, False, 0), (ArtifactType.COMIC, True, 1)],
)
async def test_comic_revision_preflight(kind, complete, index):
    from contextlib import nullcontext
    from unittest.mock import AsyncMock, MagicMock

    from notebooklm._artifacts import ArtifactsAPI

    api = MagicMock()
    api._operation_scope.return_value = nullcontext()
    api.list_comics = AsyncMock(
        return_value=[
            MagicMock(id="art", kind=kind, is_completed=complete, comic_pages=(object(),))
        ]
    )
    with pytest.raises(ValidationError):
        await ArtifactsAPI.revise_comic(api, "nb", "art", index, "redraw")
    api._revise_comic.assert_not_called()
