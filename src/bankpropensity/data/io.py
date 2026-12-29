"""Bounded readers for untrusted CSV and XLSX customer datasets."""

from __future__ import annotations

import codecs
import csv
import json
import math
import re
import zipfile
from contextlib import contextmanager
from io import StringIO, UnsupportedOperation
from pathlib import Path
from typing import BinaryIO

import pandas as pd
from openpyxl import load_workbook
from werkzeug.utils import secure_filename

ALLOWED_EXTENSIONS = {".csv", ".tsv", ".xlsx", ".json", ".jsonl", ".ndjson", ".parquet"}
MAX_STRUCTURED_FILE_BYTES = 32 * 1024 * 1024
MAX_PARQUET_FILE_BYTES = 128 * 1024 * 1024
MAX_ROWS = 50_000
MAX_COLUMNS = 200
MAX_CSV_HEADER_BYTES = 1_048_576
MAX_CELL_CHARS = 4_096
MAX_TEXT_BYTES = 64 * 1024 * 1024
MAX_XLSX_EXPANDED_BYTES = 128 * 1024 * 1024
MAX_XLSX_ZIP_ENTRIES = 10_000
MAX_XLSX_COMPRESSION_RATIO = 100
_UNSAFE_DISPLAY_RE = re.compile(r"[\x00-\x1f\x7f/\\]+")


class DatasetReadError(ValueError):
    """Raised when an uploaded dataset cannot be read within safe limits."""


def validate_and_sanitize_filename(raw_filename: str | None) -> tuple[str, str]:
    """Validate extension BEFORE sanitizing display name so non-ASCII filenames work.

    Returns ``(display_name, lower_extension)``.
    """
    original = (raw_filename or "").strip()
    if not original:
        raise DatasetReadError(
            "Choose a supported CSV, TSV, XLSX, JSON, JSONL/NDJSON, or Parquet file to upload."
        )
    extension = Path(original).suffix.lower()
    if extension not in ALLOWED_EXTENSIONS:
        raise DatasetReadError(
            "Unsupported file type. Upload CSV, TSV, XLSX, JSON, JSONL/NDJSON, or Parquet "
            "(with the parquet extra installed)."
        )

    sanitized = secure_filename(original)
    # If secure_filename stripped all non-ASCII characters (e.g., '客户.csv' -> 'csv'),
    # preserve a readable safe basename with the verified extension.
    if not sanitized or Path(sanitized).suffix.lower() != extension:
        stem = _UNSAFE_DISPLAY_RE.sub("_", Path(original).stem).strip(" ._")
        if not stem:
            stem = "dataset"
        sanitized = f"{stem[:180]}{extension}"
    if len(sanitized) > 255:
        sanitized = f"{Path(sanitized).stem[:240]}{extension}"
    return sanitized, extension


def _reset_source(source: str | Path | BinaryIO) -> None:
    if isinstance(source, (str, Path)):
        return

    # Some Python/Werkzeug upload streams implement seek() but omit seekable().
    # Test the actual operation rather than requiring that optional capability method.
    seekable = getattr(source, "seekable", None)
    if callable(seekable):
        try:
            if not seekable():
                raise DatasetReadError(
                    "The uploaded file stream must support safe seeking."
                )
        except (OSError, ValueError, AttributeError, UnsupportedOperation) as exc:
            raise DatasetReadError(
                "The uploaded file stream must support safe seeking."
            ) from exc

    seek = getattr(source, "seek", None)
    if not callable(seek):
        raise DatasetReadError("The uploaded file stream must support safe seeking.")
    try:
        seek(0)
    except (OSError, ValueError, AttributeError, UnsupportedOperation) as exc:
        raise DatasetReadError(
            "The uploaded file stream must support safe seeking."
        ) from exc


def _check_csv_header(source: str | Path | BinaryIO) -> list[str]:
    """Read and validate only the first CSV record, with a bounded header size."""
    try:
        if isinstance(source, (str, Path)):
            with Path(source).open("rb") as handle:
                raw = handle.readline(MAX_CSV_HEADER_BYTES + 1)
        else:
            _reset_source(source)
            raw = source.readline(MAX_CSV_HEADER_BYTES + 1)
            _reset_source(source)

        if len(raw) > MAX_CSV_HEADER_BYTES:
            raise DatasetReadError("The CSV header exceeds the maximum allowed size.")
        if isinstance(raw, str):
            text = raw.lstrip("\ufeff")
        else:
            text = raw.decode("utf-8-sig")
        header = next(csv.reader(StringIO(text)), [])
    except DatasetReadError:
        raise
    except (OSError, UnicodeDecodeError, csv.Error, AttributeError) as exc:
        raise DatasetReadError(
            "Could not read the CSV header. Check that the file is a valid UTF-8 CSV."
        ) from exc

    names = [str(name).strip() for name in header]
    if not names or any(not name for name in names):
        raise DatasetReadError("Every column must have a non-empty name.")
    if len(names) > MAX_COLUMNS:
        raise DatasetReadError(f"The dataset exceeds the {MAX_COLUMNS}-column limit.")
    if len(set(names)) != len(names):
        raise DatasetReadError("Column names must be unique after trimming whitespace.")
    return names


def _check_chunk_cell_limits(chunk: pd.DataFrame, accumulated_bytes: int) -> int:
    total = accumulated_bytes
    for column in chunk.columns:
        series = chunk[column]
        if pd.api.types.is_object_dtype(series.dtype) or pd.api.types.is_string_dtype(series.dtype):
            lengths = series.astype("string").str.len().fillna(0)
            if int(lengths.max()) > MAX_CELL_CHARS:
                raise DatasetReadError(
                    f"Column '{column}' contains a cell exceeding the "
                    f"{MAX_CELL_CHARS:,}-character safety limit."
                )
            total += int(lengths.sum())
            if total > MAX_TEXT_BYTES:
                raise DatasetReadError(
                    "The dataset text content exceeds the permitted memory safety limit."
                )
    return total


@contextmanager
def _open_csv_text(source: str | Path | BinaryIO):
    """Open a seekable CSV source as strict UTF-8 text without closing caller streams."""
    if isinstance(source, (str, Path)):
        with Path(source).open("r", encoding="utf-8-sig", newline="") as handle:
            yield handle
        return

    _reset_source(source)
    if isinstance(source, StringIO):
        yield source
        _reset_source(source)
        return

    # codecs.StreamReader only requires read()/readline(); unlike TextIOWrapper,
    # it does not require the caller's upload stream to expose readable() or
    # seekable(). Werkzeug's SpooledTemporaryFile differs across supported Python
    # versions, so use the stable binary-stream interface and rewind explicitly.
    reader = codecs.getreader("utf-8-sig")(source, errors="strict")
    try:
        yield reader
    finally:
        _reset_source(source)


def _validate_csv_structure(source: str | Path | BinaryIO, *, delimiter: str = ",") -> list[str]:
    """Reject ragged CSV records before pandas can reinterpret extra fields as an index."""
    try:
        with _open_csv_text(source) as handle:
            reader = csv.reader(handle, strict=True, delimiter=delimiter)
            try:
                header = next(reader)
            except StopIteration as exc:
                raise DatasetReadError("The CSV file contains no header row.") from exc
            names = [str(name).strip() for name in header]
            if not names or any(not name for name in names):
                raise DatasetReadError("Every column must have a non-empty name.")
            if len(names) > MAX_COLUMNS:
                raise DatasetReadError(f"The dataset exceeds the {MAX_COLUMNS}-column limit.")
            if len(set(names)) != len(names):
                raise DatasetReadError("Column names must be unique after trimming whitespace.")

            width = len(names)
            row_count = 0
            text_bytes = 0
            for record in reader:
                if not record or all(value == "" for value in record):
                    continue
                if len(record) != width:
                    raise DatasetReadError(
                        f"CSV record ending at line {reader.line_num} has "
                        f"{len(record)} fields; expected {width}."
                    )
                row_count += 1
                if row_count > MAX_ROWS:
                    raise DatasetReadError(f"The dataset exceeds the {MAX_ROWS:,}-row limit.")
                for value in record:
                    if len(value) > MAX_CELL_CHARS:
                        raise DatasetReadError(
                            f"A CSV cell exceeds the {MAX_CELL_CHARS:,}-character safety limit."
                        )
                    text_bytes += len(value.encode("utf-8"))
                    if text_bytes > MAX_TEXT_BYTES:
                        raise DatasetReadError(
                            "The dataset text content exceeds the permitted memory safety limit."
                        )
            if row_count == 0:
                raise DatasetReadError("The uploaded dataset contains no data rows.")
            return names
    except DatasetReadError:
        raise
    except (OSError, UnicodeDecodeError, csv.Error, RecursionError) as exc:
        raise DatasetReadError(
            "Could not read the CSV. Check its UTF-8 encoding, quoting, and row structure."
        ) from exc


def _read_csv_bounded(source: str | Path | BinaryIO, *, delimiter: str = ",") -> pd.DataFrame:
    _validate_csv_structure(source, delimiter=delimiter)
    _reset_source(source)
    reader = pd.read_csv(
        source,
        chunksize=5_000,
        low_memory=False,
        on_bad_lines="error",
        encoding="utf-8-sig",
        sep=delimiter,
    )
    chunks: list[pd.DataFrame] = []
    row_count = 0
    text_bytes = 0
    try:
        for chunk in reader:
            if len(chunk.columns) > MAX_COLUMNS:
                raise DatasetReadError(f"The dataset exceeds the {MAX_COLUMNS}-column limit.")
            row_count += len(chunk)
            if row_count > MAX_ROWS:
                raise DatasetReadError(f"The dataset exceeds the {MAX_ROWS:,}-row limit.")
            text_bytes = _check_chunk_cell_limits(chunk, text_bytes)
            chunks.append(chunk)
    except DatasetReadError:
        raise
    except Exception as exc:
        raise DatasetReadError(
            "Could not read the CSV. Check its encoding, quoting, and column structure."
        ) from exc

    if not chunks:
        raise DatasetReadError("The uploaded dataset contains no data rows.")
    return pd.concat(chunks, ignore_index=True)


def _check_xlsx_container(source: str | Path | BinaryIO) -> None:
    """Reject ZIP bombs by actually streaming decompression up to the byte limit."""
    _reset_source(source)
    try:
        with zipfile.ZipFile(source) as archive:
            entries = archive.infolist()
            if len(entries) > MAX_XLSX_ZIP_ENTRIES:
                raise DatasetReadError("The Excel workbook contains too many internal files.")
            declared_total = sum(item.file_size for item in entries)
            if declared_total > MAX_XLSX_EXPANDED_BYTES:
                raise DatasetReadError(
                    "The Excel workbook expands beyond the permitted processing size."
                )
            # Actually decompress members with a hard streaming cap so spoofed central
            # directory headers cannot bypass the bomb guard.
            actual_total = 0
            for item in entries:
                if item.is_dir():
                    continue
                if item.file_size > 0:
                    ratio = item.file_size / max(item.compress_size, 1)
                    if ratio > MAX_XLSX_COMPRESSION_RATIO:
                        raise DatasetReadError(
                            "The Excel workbook has an unsafe compression ratio."
                        )
                member_bytes = 0
                with archive.open(item, "r") as member:
                    while chunk := member.read(65_536):
                        member_bytes += len(chunk)
                        actual_total += len(chunk)
                        if actual_total > MAX_XLSX_EXPANDED_BYTES:
                            raise DatasetReadError(
                                "The Excel workbook expanded beyond the permitted processing size."
                            )
                        if (
                            item.compress_size > 0
                            and (member_bytes / max(item.compress_size, 1))
                            > MAX_XLSX_COMPRESSION_RATIO
                        ):
                            raise DatasetReadError(
                                "The Excel workbook has an unsafe actual compression ratio."
                            )
    except DatasetReadError:
        raise
    except (OSError, zipfile.BadZipFile, RuntimeError) as exc:
        raise DatasetReadError("The uploaded XLSX file is not a valid Excel workbook.") from exc
    finally:
        _reset_source(source)


def _read_xlsx_bounded(
    source: str | Path | BinaryIO,
    *,
    sheet_name: str | None = None,
) -> pd.DataFrame:
    _check_xlsx_container(source)
    _reset_source(source)
    workbook = None
    try:
        workbook = load_workbook(source, read_only=True, data_only=True)
        if sheet_name is not None:
            if sheet_name not in workbook.sheetnames:
                raise DatasetReadError("The requested Excel worksheet does not exist.")
            worksheet = workbook[sheet_name]
        else:
            worksheet = workbook.active

        max_columns = worksheet.max_column or 0
        max_rows = worksheet.max_row or 0
        if max_columns > MAX_COLUMNS:
            raise DatasetReadError(f"The dataset exceeds the {MAX_COLUMNS}-column limit.")
        if max_rows > MAX_ROWS + 1:
            raise DatasetReadError(f"The dataset exceeds the {MAX_ROWS:,}-row limit.")

        iterator = worksheet.iter_rows(values_only=True)
        try:
            raw_header = next(iterator)
        except StopIteration:
            raise DatasetReadError("The Excel workbook contains no header row.")

        headers = [str(value).strip() if value is not None else "" for value in raw_header]
        while headers and headers[-1] == "":
            headers.pop()
        if not headers or any(not name for name in headers):
            raise DatasetReadError("Every column must have a non-empty name.")
        if len(headers) > MAX_COLUMNS:
            raise DatasetReadError(f"The dataset exceeds the {MAX_COLUMNS}-column limit.")
        if len(set(headers)) != len(headers):
            raise DatasetReadError("Column names must be unique after trimming whitespace.")

        # Enforce hard row, cell-char, and total-text-byte limits regardless of metadata.
        records: list[tuple[object, ...]] = []
        text_bytes = 0
        for row_number, row in enumerate(iterator, start=1):
            if row_number > MAX_ROWS:
                raise DatasetReadError(f"The dataset exceeds the {MAX_ROWS:,}-row limit.")
            values = tuple(row[: len(headers)])
            if len(values) < len(headers):
                values += (None,) * (len(headers) - len(values))
            if any(value is not None for value in values):
                for cell in values:
                    if isinstance(cell, str):
                        if len(cell) > MAX_CELL_CHARS:
                            raise DatasetReadError(
                                f"Workbook contains a cell exceeding the "
                                f"{MAX_CELL_CHARS:,}-character safety limit."
                            )
                        text_bytes += len(cell)
                        if text_bytes > MAX_TEXT_BYTES:
                            raise DatasetReadError(
                                "The workbook text content exceeds the permitted memory limit."
                            )
                records.append(values)

        return pd.DataFrame.from_records(records, columns=headers)
    except DatasetReadError:
        raise
    except Exception as exc:
        raise DatasetReadError(
            "Could not read the Excel workbook. Check that it is a valid, unencrypted XLSX file."
        ) from exc
    finally:
        if workbook is not None:
            workbook.close()
        _reset_source(source)



def _read_bounded_bytes(source: str | Path | BinaryIO, limit: int) -> bytes:
    _reset_source(source)
    try:
        if isinstance(source, (str, Path)):
            with Path(source).open("rb") as handle:
                payload = handle.read(limit + 1)
        else:
            payload = source.read(limit + 1)
        if isinstance(payload, str):
            payload = payload.encode("utf-8")
        if len(payload) > limit:
            raise DatasetReadError("The structured dataset exceeds the permitted upload size.")
        return bytes(payload)
    except DatasetReadError:
        raise
    except Exception as exc:
        raise DatasetReadError("Could not read the structured dataset file.") from exc
    finally:
        _reset_source(source)


def _json_object_without_duplicate_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise DatasetReadError(f"JSON object contains duplicate key '{key}'.")
        result[key] = value
    return result


def _reject_json_constant(value: str):
    raise DatasetReadError(f"JSON numeric constant '{value}' is not finite and is not supported.")


def _json_records_to_frame(records: list[object]) -> pd.DataFrame:
    if not isinstance(records, list) or not records:
        raise DatasetReadError("JSON datasets must contain a non-empty array of row objects.")
    if len(records) > MAX_ROWS:
        raise DatasetReadError(f"The dataset exceeds the {MAX_ROWS:,}-row limit.")
    columns: list[str] = []
    normalized: list[dict[str, object]] = []
    text_bytes = 0
    for row_number, record in enumerate(records, start=1):
        if not isinstance(record, dict):
            raise DatasetReadError(f"JSON row {row_number} must be an object with named fields.")
        clean_row: dict[str, object] = {}
        for raw_name, value in record.items():
            if not isinstance(raw_name, str):
                raise DatasetReadError("JSON column names must be strings.")
            name = raw_name.strip()
            if not name:
                raise DatasetReadError("Every column must have a non-empty name.")
            if name in clean_row:
                raise DatasetReadError(
                    "JSON column names must be unique after trimming whitespace."
                )
            if isinstance(value, (dict, list)):
                raise DatasetReadError(
                    f"Nested JSON values are not supported in column '{name}'. "
                    "Flatten the field first."
                )
            if value is not None and not isinstance(value, (str, int, float, bool)):
                raise DatasetReadError(f"Column '{name}' contains an unsupported JSON value.")
            if isinstance(value, float) and not math.isfinite(value):
                raise DatasetReadError(f"Column '{name}' contains a non-finite number.")
            if isinstance(value, str):
                if len(value) > MAX_CELL_CHARS:
                    raise DatasetReadError(
                        f"Column '{name}' contains a cell exceeding the "
                        f"{MAX_CELL_CHARS:,}-character limit."
                    )
                text_bytes += len(value.encode("utf-8"))
            text_bytes += len(name.encode("utf-8"))
            if text_bytes > MAX_TEXT_BYTES:
                raise DatasetReadError(
                    "The dataset text content exceeds the permitted memory safety limit."
                )
            clean_row[name] = value
            if name not in columns:
                columns.append(name)
                if len(columns) > MAX_COLUMNS:
                    raise DatasetReadError(f"The dataset exceeds the {MAX_COLUMNS}-column limit.")
        normalized.append(clean_row)
    if not columns:
        raise DatasetReadError("JSON records do not contain any named columns.")
    return pd.DataFrame.from_records(normalized, columns=columns)


def _read_json_bounded(source: str | Path | BinaryIO, *, lines: bool = False) -> pd.DataFrame:
    payload = _read_bounded_bytes(source, MAX_STRUCTURED_FILE_BYTES)
    try:
        text = payload.decode("utf-8-sig")
        if lines:
            records: list[object] = []
            for line_number, line in enumerate(text.splitlines(), start=1):
                if not line.strip():
                    continue
                try:
                    records.append(json.loads(
                        line,
                        object_pairs_hook=_json_object_without_duplicate_keys,
                        parse_constant=_reject_json_constant,
                    ))
                except DatasetReadError:
                    raise
                except (json.JSONDecodeError, RecursionError) as exc:
                    raise DatasetReadError(f"Invalid JSON on line {line_number}.") from exc
                if len(records) > MAX_ROWS:
                    raise DatasetReadError(f"The dataset exceeds the {MAX_ROWS:,}-row limit.")
        else:
            records = json.loads(
                text,
                object_pairs_hook=_json_object_without_duplicate_keys,
                parse_constant=_reject_json_constant,
            )
    except DatasetReadError:
        raise
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
        raise DatasetReadError(
            "Could not parse JSON. Use UTF-8 JSON records with one object per row."
        ) from exc
    return _json_records_to_frame(records)


def _read_parquet_bounded(source: str | Path | BinaryIO) -> pd.DataFrame:
    try:
        import pyarrow.parquet as parquet
    except ImportError as exc:
        raise DatasetReadError(
            "Parquet support is optional. Install the optional 'parquet' extra with "
            "'pip install bankpropensity-ai[parquet]' and retry."
        ) from exc
    _reset_source(source)
    try:
        if isinstance(source, (str, Path)):
            size = Path(source).stat().st_size
            parquet_source = str(source)
        else:
            position = source.tell()
            source.seek(0, 2)
            size = source.tell()
            source.seek(position)
            parquet_source = source
        if size > MAX_PARQUET_FILE_BYTES:
            raise DatasetReadError("The Parquet file exceeds the 128 MiB compressed-file limit.")
        parquet_file = parquet.ParquetFile(parquet_source)
        metadata = parquet_file.metadata
        if metadata.num_rows <= 0:
            raise DatasetReadError("The uploaded Parquet file contains no data rows.")
        if metadata.num_rows > MAX_ROWS:
            raise DatasetReadError(f"The dataset exceeds the {MAX_ROWS:,}-row limit.")
        if metadata.num_columns > MAX_COLUMNS:
            raise DatasetReadError(f"The dataset exceeds the {MAX_COLUMNS}-column limit.")
        chunks = []
        text_bytes = 0
        expanded_bytes = 0
        for batch in parquet_file.iter_batches(batch_size=2_000):
            expanded_bytes += int(batch.nbytes)
            if expanded_bytes > MAX_XLSX_EXPANDED_BYTES:
                raise DatasetReadError(
                    "The Parquet data expands beyond the 128 MiB processing limit."
                )
            chunk = batch.to_pandas()
            if chunk.columns.duplicated().any():
                raise DatasetReadError("Parquet column names must be unique.")
            for column in chunk.columns:
                if chunk[column].map(
                    lambda value: isinstance(value, (dict, list, tuple, set))
                ).any():
                    raise DatasetReadError(
                        f"Nested values in Parquet column '{column}' are not supported. "
                        "Flatten the field first."
                    )
            text_bytes = _check_chunk_cell_limits(chunk, text_bytes)
            chunks.append(chunk)
        if not chunks:
            raise DatasetReadError("The uploaded Parquet file contains no data rows.")
        frame = pd.concat(chunks, ignore_index=True)
        if len(frame) != metadata.num_rows:
            raise DatasetReadError("The Parquet row count changed while reading the file.")
        return frame
    except DatasetReadError:
        raise
    except Exception as exc:
        raise DatasetReadError(
            "Could not read Parquet. Check that it is a valid, supported Parquet file."
        ) from exc
    finally:
        _reset_source(source)


def read_dataset(
    source: str | Path | BinaryIO,
    filename: str | None = None,
    *,
    sheet_name: str | None = None,
) -> pd.DataFrame:
    """Read supported tabular formats with row, column, cell and expansion limits."""
    name = filename or (str(source) if isinstance(source, (str, Path)) else "")
    suffix = Path(name).suffix.lower()
    if suffix not in ALLOWED_EXTENSIONS:
        raise DatasetReadError(
            "Unsupported file type. Upload CSV, TSV, XLSX, JSON, JSONL/NDJSON, or Parquet."
        )
    if suffix == ".csv":
        frame = _read_csv_bounded(source)
    elif suffix == ".tsv":
        frame = _read_csv_bounded(source, delimiter="\t")
    elif suffix == ".xlsx":
        frame = _read_xlsx_bounded(source, sheet_name=sheet_name)
    elif suffix == ".json":
        frame = _read_json_bounded(source)
    elif suffix in {".jsonl", ".ndjson"}:
        frame = _read_json_bounded(source, lines=True)
    else:
        frame = _read_parquet_bounded(source)

    if frame.empty:
        raise DatasetReadError("The uploaded dataset contains no non-empty records.")

    cleaned = [str(column).strip() for column in frame.columns]
    if any(not name for name in cleaned):
        raise DatasetReadError("Every column must have a non-empty name.")
    if len(set(cleaned)) != len(cleaned):
        raise DatasetReadError("Column names must be unique after trimming whitespace.")
    frame.columns = cleaned

    frame = frame.dropna(how="all").reset_index(drop=True)
    if frame.empty:
        raise DatasetReadError("The uploaded dataset contains no non-empty records.")
    return frame
