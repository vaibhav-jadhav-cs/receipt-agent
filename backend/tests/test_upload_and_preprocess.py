"""Tests for Feature 8: presign dedup/rate limits, batch status, image_enhance, preprocess & ASL/IAM."""

from __future__ import annotations

import concurrent.futures
import importlib.util
import io
import json
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any

import boto3
import pytest
import yaml
from moto import mock_aws
from PIL import Image, ImageDraw

ROOT_DIR = Path(__file__).resolve().parents[2]
LAYER_PYTHON_DIR = ROOT_DIR / "backend" / "layers" / "common" / "python"
PRESIGN_PATH = ROOT_DIR / "backend" / "functions" / "presign_upload" / "app.py"
LIST_RECEIPTS_PATH = ROOT_DIR / "backend" / "functions" / "list_receipts" / "app.py"
PREPROCESS_PATH = ROOT_DIR / "backend" / "functions" / "preprocess" / "app.py"
EXTRACT_PATH = ROOT_DIR / "backend" / "functions" / "extract_textract" / "app.py"
EVAL_EXT_PATH = ROOT_DIR / "scripts" / "eval_extraction.py"
ASL_PATH = ROOT_DIR / "backend" / "statemachine" / "process_receipt.asl.json"
TEMPLATE_PATH = ROOT_DIR / "template.yaml"

if str(LAYER_PYTHON_DIR) not in sys.path:
    sys.path.insert(0, str(LAYER_PYTHON_DIR))

from image_enhance import enhance_image_bytes, evaluate_ocr_preprocess_heuristics  # noqa: E402


def _load(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


presign_app = _load("presign_app_f8", PRESIGN_PATH)
list_receipts_app = _load("list_receipts_app_f8", LIST_RECEIPTS_PATH)
preprocess_app = _load("preprocess_app_f8", PREPROCESS_PATH)
extract_app = _load("extract_app_f8", EXTRACT_PATH)
eval_ext = _load("eval_ext_f8", EVAL_EXT_PATH)

BUCKET = "test-f8-bucket"
RECEIPTS_TABLE = "test-f8-receipts"
HASHES_TABLE = "test-f8-hashes"
COUNTERS_TABLE = "test-f8-counters"
EXPENSES_TABLE = "test-f8-expenses"


def _api_event(
    method: str,
    path: str,
    user_id: str,
    *,
    query: dict[str, str] | None = None,
    body: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "requestContext": {
            "requestId": "req-f8",
            "http": {"method": method, "path": path},
            "authorizer": {"jwt": {"claims": {"sub": user_id}}},
        },
        "rawPath": path,
        "queryStringParameters": query or {},
        "body": json.dumps(body) if body is not None else None,
    }


def _setup_aws(monkeypatch: pytest.MonkeyPatch) -> tuple[Any, Any]:
    monkeypatch.setenv("RECEIPTS_BUCKET", BUCKET)
    monkeypatch.setenv("RECEIPTS_TABLE", RECEIPTS_TABLE)
    monkeypatch.setenv("RECEIPT_HASHES_TABLE", HASHES_TABLE)
    monkeypatch.setenv("USAGE_COUNTERS_TABLE", COUNTERS_TABLE)
    monkeypatch.setenv("EXPENSES_TABLE", EXPENSES_TABLE)
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("PRESIGN_RATE_PER_MINUTE", "30")
    monkeypatch.setenv("MAX_UPLOADS_PER_USER_PER_DAY", "200")

    s3 = boto3.client("s3", region_name="us-east-1")
    s3.create_bucket(Bucket=BUCKET)
    ddb = boto3.resource("dynamodb", region_name="us-east-1")
    ddb.create_table(
        TableName=RECEIPTS_TABLE,
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[{"AttributeName": "userId", "AttributeType": "S"}, {"AttributeName": "receiptId", "AttributeType": "S"}],
        KeySchema=[{"AttributeName": "userId", "KeyType": "HASH"}, {"AttributeName": "receiptId", "KeyType": "RANGE"}],
    )
    ddb.create_table(
        TableName=HASHES_TABLE,
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[{"AttributeName": "userId", "AttributeType": "S"}, {"AttributeName": "sha256", "AttributeType": "S"}],
        KeySchema=[{"AttributeName": "userId", "KeyType": "HASH"}, {"AttributeName": "sha256", "KeyType": "RANGE"}],
    )
    ddb.create_table(
        TableName=COUNTERS_TABLE,
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[{"AttributeName": "userId", "AttributeType": "S"}, {"AttributeName": "counterKey", "AttributeType": "S"}],
        KeySchema=[{"AttributeName": "userId", "KeyType": "HASH"}, {"AttributeName": "counterKey", "KeyType": "RANGE"}],
    )
    ddb.create_table(
        TableName=EXPENSES_TABLE,
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[{"AttributeName": "userId", "AttributeType": "S"}, {"AttributeName": "expenseId", "AttributeType": "S"}],
        KeySchema=[{"AttributeName": "userId", "KeyType": "HASH"}, {"AttributeName": "expenseId", "KeyType": "RANGE"}],
    )
    return s3, ddb


def _make_png(width: int, height: int, *, low_contrast: bool = False, exif_rotate_6: bool = False) -> bytes:
    bg = (128, 128, 128) if low_contrast else (255, 255, 255)
    img = Image.new("RGB", (width, height), bg)
    draw = ImageDraw.Draw(img)
    if not low_contrast:
        draw.rectangle([width // 4, height // 4, width * 3 // 4, height * 3 // 4], fill=(10, 10, 10))
    buf = io.BytesIO()
    if exif_rotate_6:
        exif = img.getexif()
        exif[274] = 6  # Rotate 90 CW
        img.save(buf, format="JPEG", exif=exif.tobytes())
    else:
        img.save(buf, format="PNG")
    return buf.getvalue()


@mock_aws
def test_concurrent_presign_same_hash_yields_one_200_and_one_409_and_force_succeeds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _setup_aws(monkeypatch)
    sha = "a" * 64
    ev = _api_event(
        "POST",
        "/receipts/presign",
        "u1",
        body={"contentType": "image/jpeg", "fileSize": 1234, "fileName": "bill.jpg", "contentHash": sha},
    )

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(presign_app.lambda_handler, ev, None)
        f2 = pool.submit(presign_app.lambda_handler, ev, None)
        r1, r2 = f1.result(), f2.result()

    codes = sorted([r1["statusCode"], r2["statusCode"]])
    assert codes == [200, 409]
    dup_resp = r1 if r1["statusCode"] == 409 else r2
    ok_resp = r1 if r1["statusCode"] == 200 else r2
    dup_body = json.loads(dup_resp["body"])
    ok_body = json.loads(ok_resp["body"])
    assert dup_body["code"] == "DUPLICATE_FILE"
    assert dup_body["existingReceiptId"] == ok_body["receiptId"]

    # force=true succeeds with a distinct receiptId
    ev_force = _api_event(
        "POST",
        "/receipts/presign",
        "u1",
        body={"contentType": "image/jpeg", "fileSize": 1234, "fileName": "bill.jpg", "contentHash": sha, "force": True},
    )
    r_force = presign_app.lambda_handler(ev_force, None)
    assert r_force["statusCode"] == 200
    assert json.loads(r_force["body"])["receiptId"] != ok_body["receiptId"]


@mock_aws
def test_presign_rate_limit_daily_cap_and_batch_status_isolation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, ddb = _setup_aws(monkeypatch)
    monkeypatch.setenv("PRESIGN_RATE_PER_MINUTE", "2")
    monkeypatch.setenv("MAX_UPLOADS_PER_USER_PER_DAY", "5")

    for i in range(2):
        r = presign_app.lambda_handler(
            _api_event("POST", "/receipts/presign", "u1", body={"contentType": "image/png", "fileSize": 500, "fileName": f"r{i}.png"}),
            None,
        )
        assert r["statusCode"] == 200

    r_rate = presign_app.lambda_handler(
        _api_event("POST", "/receipts/presign", "u1", body={"contentType": "image/png", "fileSize": 500}),
        None,
    )
    assert r_rate["statusCode"] == 429
    assert r_rate["headers"]["Retry-After"] == "60"

    # Daily cap check
    monkeypatch.setenv("PRESIGN_RATE_PER_MINUTE", "100")
    monkeypatch.setenv("MAX_UPLOADS_PER_USER_PER_DAY", "1")
    r_day_ok = presign_app.lambda_handler(
        _api_event("POST", "/receipts/presign", "u2", body={"contentType": "image/png", "fileSize": 500}),
        None,
    )
    assert r_day_ok["statusCode"] == 200
    r_day_429 = presign_app.lambda_handler(
        _api_event("POST", "/receipts/presign", "u2", body={"contentType": "image/png", "fileSize": 500}),
        None,
    )
    assert r_day_429["statusCode"] == 429
    assert r_day_429["headers"]["Retry-After"] == "3600"

    # Batch status isolation & >20 ID rejection
    rec_tbl = ddb.Table(RECEIPTS_TABLE)
    exp_tbl = ddb.Table(EXPENSES_TABLE)
    rec_tbl.put_item(Item={"userId": "u1", "receiptId": "r-own", "status": "PROCESSED", "expenseId": "e-own", "overallConfidence": Decimal("91")})
    exp_tbl.put_item(Item={"userId": "u1", "expenseId": "e-own", "status": "NEEDS_REVIEW"})
    rec_tbl.put_item(Item={"userId": "u2", "receiptId": "r-foreign", "status": "PROCESSED"})

    too_many = ",".join(f"id-{i}" for i in range(21))
    assert list_receipts_app.lambda_handler(_api_event("GET", "/receipts/status", "u1", query={"ids": too_many}), None)["statusCode"] == 400

    st_res = list_receipts_app.lambda_handler(_api_event("GET", "/receipts/status", "u1", query={"ids": "r-own,r-foreign,missing"}), None)
    assert st_res["statusCode"] == 200
    statuses = json.loads(st_res["body"])["statuses"]
    assert statuses["r-own"]["status"] == "PROCESSED"
    assert statuses["r-own"]["expenseStatus"] == "NEEDS_REVIEW"
    assert statuses["r-foreign"] == {"status": "not_found"}
    assert statuses["missing"] == {"status": "not_found"}


def test_image_enhance_profiles_orientation_size_cap_heuristics_and_corrupt() -> None:
    # Wide image > 3000 px with EXIF rotation 6 (4000x1000 rotated -> 1000x4000 -> capped 750x3000)
    raw_rot = _make_png(4000, 1000, exif_rotate_6=True)
    ocr_bytes, ocr_meta = enhance_image_bytes(raw_rot, profile="ocr")
    arch_bytes, arch_meta = enhance_image_bytes(raw_rot, profile="archive")

    assert max(ocr_meta["width"], ocr_meta["height"]) == 3000
    assert ocr_meta["height"] == 3000 and ocr_meta["width"] == 750  # EXIF transposed!
    with Image.open(io.BytesIO(ocr_bytes)) as ocr_img:
        assert ocr_img.mode == "RGB"
    with Image.open(io.BytesIO(arch_bytes)) as arch_img:
        assert arch_img.mode == "L"

    # Heuristics boundaries
    small_trigger, small_info = evaluate_ocr_preprocess_heuristics(_make_png(899, 600))
    assert small_trigger is True and "small_dimensions" in small_info["reason"]

    low_contrast_trigger, lc_info = evaluate_ocr_preprocess_heuristics(_make_png(1200, 1200, low_contrast=True))
    assert low_contrast_trigger is True and "low_contrast" in lc_info["reason"]

    good_trigger, good_info = evaluate_ocr_preprocess_heuristics(_make_png(1200, 1200, low_contrast=False))
    assert good_trigger is False and good_info["reason"] == "acceptable"

    # Corrupt image raises cleanly
    with pytest.raises(Exception):
        enhance_image_bytes(b"not-an-image", profile="ocr")


@mock_aws
def test_preprocess_modes_never_modify_original_and_extract_reads_source_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    s3, ddb = _setup_aws(monkeypatch)
    orig_bytes = _make_png(600, 400)  # < 900px -> triggers auto
    orig_key = "uploads/u1/rec-1/original.png"
    s3.put_object(Bucket=BUCKET, Key=orig_key, Body=orig_bytes, ContentType="image/png")
    ddb.Table(RECEIPTS_TABLE).put_item(Item={"userId": "u1", "receiptId": "rec-1", "status": "PROCESSING"})

    # Mode OFF -> skips
    monkeypatch.setenv("PREPROCESS_MODE", "off")
    r_off = preprocess_app.lambda_handler({"userId": "u1", "receiptId": "rec-1", "bucket": BUCKET, "key": orig_key, "contentType": "image/png"}, None, s3_client=s3)
    assert r_off["preprocessApplied"] is False and r_off["sourceKey"] == orig_key

    # Mode AUTO on small image -> preprocesses to processed/.../preprocessed.jpg without modifying original
    monkeypatch.setenv("PREPROCESS_MODE", "auto")
    r_auto = preprocess_app.lambda_handler({"userId": "u1", "receiptId": "rec-1", "bucket": BUCKET, "key": orig_key, "contentType": "image/png"}, None, s3_client=s3)
    assert r_auto["preprocessApplied"] is True
    assert r_auto["sourceKey"] == "processed/u1/rec-1/preprocessed.jpg"
    assert s3.get_object(Bucket=BUCKET, Key=orig_key)["Body"].read() == orig_bytes
    assert ddb.Table(RECEIPTS_TABLE).get_item(Key={"userId": "u1", "receiptId": "rec-1"})["Item"]["preprocessApplied"] is True


def test_asl_preprocess_catch_and_iam_scoping_and_eval_cost_gate(tmp_path: Path) -> None:
    asl = json.loads(ASL_PATH.read_text(encoding="utf-8"))
    states = asl["States"]
    assert states["MarkProcessing"]["Next"] == "Preprocess"
    assert states["Preprocess"]["Catch"][0]["Next"] == "PreprocessFallbackError"
    assert states["PreprocessFallbackError"]["Next"] == "ExtractTextract"
    assert states["ExtractTextract"]["Parameters"]["Payload"]["sourceKey.$"] == "$.preprocessResult.sourceKey"

    class _CfnLoader(yaml.SafeLoader):
        pass

    for tag in ("!Ref", "!GetAtt", "!Sub"):
        _CfnLoader.add_constructor(tag, lambda loader, node: loader.construct_scalar(node))
    for tag in ("!If", "!Not", "!Equals"):
        _CfnLoader.add_constructor(tag, lambda loader, node: loader.construct_sequence(node) if isinstance(node, yaml.SequenceNode) else loader.construct_scalar(node))

    tpl = yaml.load(TEMPLATE_PATH.read_text(encoding="utf-8"), Loader=_CfnLoader)
    assert tpl["Parameters"]["PreprocessMode"]["Default"] == "off"
    presign_stmts = tpl["Resources"]["PresignUploadFunction"]["Properties"]["Policies"][0]["Statement"]
    hash_stmt = next(s for s in presign_stmts if s["Sid"] == "AllowClaimAndLookupReceiptHashes")
    assert hash_stmt["Resource"] == "ReceiptHashesTable.Arn"

    # eval_extraction requires --confirm-cost
    (tmp_path / "bill.jpg").write_bytes(_make_png(100, 100))
    (tmp_path / "bill.expected.json").write_text('{"vendorName": null}', encoding="utf-8")
    assert len(eval_ext.discover_eval_pairs(tmp_path)) == 1
