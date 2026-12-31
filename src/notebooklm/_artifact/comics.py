"""Shared comic page selection for the SDK and prepared PDF downloads."""

from .._types.artifact_content import ArtifactSlide
from ..exceptions import ArtifactDownloadError, ValidationError


def comic_download_url(
    pdf: str | None, pages: tuple[ArtifactSlide, ...], representation: str | None
) -> str:
    try:
        url = None
        if representation in (None, "pdf"):
            url = pdf
        else:
            if (
                not representation
                or not representation.startswith("png:")
                or not representation[4:].isdecimal()
            ):
                raise ValidationError("Expected PDF or a comic page index")
            index = int(representation[4:])
            if index >= len(pages):
                raise ValidationError(f"Comic page {index} out of range ({len(pages)} pages)")
            url = pages[index].image_url
        if not url:
            del url
            raise ArtifactDownloadError(
                "comic", details="No download URL for this comic representation"
            )
    finally:
        del pdf, pages
    return url
