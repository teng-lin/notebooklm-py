"""Read-only inventory of legacy Data Tables for a protected CI account."""

import csv
from collections.abc import Callable
from pathlib import Path
from tempfile import TemporaryDirectory

from notebooklm import NotebookLMClient


async def inspect_data_tables(client: NotebookLMClient, emit: Callable[[str], object]) -> None:
    try:
        notebooks = await client.notebooks.list()
    except Exception as exc:  # noqa: BLE001 - report only the type
        emit(f"DATA_TABLE_INVENTORY unavailable={type(exc).__name__}")
        return

    failures = 0
    with_tables = 0
    tables = 0
    completed = 0
    download = "no_completed_table"
    for notebook in notebooks:
        try:
            artifacts = await client.artifacts.list_data_tables(notebook.id)
        except Exception:  # noqa: BLE001 - disclose no notebook details
            failures += 1
            continue
        with_tables += bool(artifacts)
        tables += len(artifacts)
        completed += sum(table.is_completed for table in artifacts)
        for table in artifacts:
            if table.is_completed and download != "csv_read":
                try:
                    with TemporaryDirectory(prefix="nlm-legacy-table-") as folder:
                        target = Path(folder) / "table.csv"
                        await client.artifacts.download_data_table(
                            notebook.id, str(target), artifact_id=table.id
                        )
                        with target.open(encoding="utf-8-sig", newline="") as handle:
                            download = "csv_read" if next(csv.reader(handle), None) else "empty_csv"
                except Exception as exc:  # noqa: BLE001 - report only the type
                    download = type(exc).__name__
    emit(
        f"DATA_TABLE_INVENTORY notebooks={len(notebooks)} lookup_failures={failures} "
        f"with_tables={with_tables} tables={tables} completed={completed} download={download}"
    )
