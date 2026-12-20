"""Receive a browser's folder as a bounded multipart upload and import its report."""

import shutil
from collections.abc import AsyncGenerator
from pathlib import Path, PureWindowsPath
from tempfile import TemporaryDirectory

from starlette.datastructures import FormData, UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser
from starlette.requests import Request

from etal.reports.seed import import_seed
from etal.storage import Report, Storage

MAX_UPLOAD_FILES = 1000


async def _bounded_body(request: Request, limit: int) -> AsyncGenerator[bytes, None]:
    received = 0
    async for chunk in request.stream():
        received += len(chunk)
        if received > limit:
            raise MultiPartException("The upload is too large for the report size limit.")
        yield chunk


class _FolderParser(MultiPartParser):
    # Keep only very small files in memory; larger files are spooled to disk.
    spool_max_size = 16 * 1024
    complete = False

    def on_end(self) -> None:
        self.complete = True

    async def parse(self) -> FormData:
        form = await super().parse()
        if not self.complete:
            # The multipart parser may finish reading an incomplete final part.
            for file in self._files_to_close_on_error:
                file.close()
            raise MultiPartException("The folder upload was incomplete. Choose it again and retry.")
        return form


async def receive_seed(
    request: Request, storage: Storage, max_bytes: int
) -> tuple[Report | None, list[str], bool]:
    """Return the imported report, problems, and the submitted visibility choice."""
    # Allow bounded multipart overhead for filenames, boundaries and headers.
    if request.headers.get("content-type", "").split(";", 1)[0].lower() != "multipart/form-data":
        return None, ["Choose a folder containing report.md."], True
    body = _bounded_body(request, max_bytes + 8 * 2**20)
    parser = _FolderParser(
        request.headers, body, max_files=MAX_UPLOAD_FILES, max_fields=2, max_part_size=4096
    )
    try:
        form = await parser.parse()
    except MultiPartException as error:
        return None, [error.message], "give_to_all" in dict(parser.items)
    except OSError:
        return None, ["The uploaded files could not be saved."], "give_to_all" in dict(parser.items)
    try:
        give_to_all = "give_to_all" in form
        uploads = form.getlist("files")
        try:
            if any(
                name != "files" and isinstance(value, UploadFile)
                for name, value in form.multi_items()
            ):
                raise ValueError("The upload contains an unexpected file field.")
            if not uploads or any(not isinstance(file, UploadFile) for file in uploads):
                raise ValueError("Choose a folder containing report.md.")
            files = [file for file in uploads if isinstance(file, UploadFile)]
            report, problems = _import_folder(storage, files, max_bytes, give_to_all)
        except ValueError as error:
            return None, [str(error)], give_to_all
        except OSError:
            return (
                None,
                ["The uploaded files could not be saved. Check their names and retry."],
                give_to_all,
            )
        return report, problems, give_to_all
    finally:
        await form.close()


def _import_folder(
    storage: Storage, files: list[UploadFile], max_bytes: int, give_to_all: bool
) -> tuple[Report | None, list[str]]:
    if sum(file.size or 0 for file in files) > max_bytes:
        raise ValueError(f"The folder exceeds the report size limit of {max_bytes} bytes.")
    paths = [_relative_path(file.filename or "") for file in files]
    if len({path.parts[0] for path in paths}) != 1:
        raise ValueError("Choose a single report folder.")
    if len(set(paths)) != len(paths):
        raise ValueError("The uploaded folder contains duplicate file paths.")
    root = paths[0].parts[0]
    if Path(root, "report.md") not in paths:
        raise ValueError("The selected folder has no report.md at its top level.")
    with TemporaryDirectory(prefix="etal-seed-") as temporary:
        staging = Path(temporary)
        for path, file in zip(paths, files, strict=True):
            target = staging / path
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as output:
                shutil.copyfileobj(file.file, output)
        return import_seed(storage, staging / root, max_bytes=max_bytes, give_to_all=give_to_all)


def _relative_path(filename: str) -> Path:
    # Check components before Path can normalize away traversal segments or empty components.
    parts = filename.split("/")
    if (
        len(parts) < 2
        or any(part in ("", ".", "..") for part in parts)
        or "\\" in filename
        or PureWindowsPath(filename).drive
        or any(ord(char) < 32 for char in filename)
    ):
        raise ValueError("The uploaded folder contains an invalid relative file path.")
    if any(part.casefold() == ".etal" for part in parts):
        raise ValueError(
            "The selected folder contains .etal data. Choose a dedicated report folder."
        )
    return Path(*parts)
