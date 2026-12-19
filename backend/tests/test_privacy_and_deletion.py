"""Tests for Feature 10 Part C: Privacy Data Export & Complete Account Deletion."""

from __future__ import annotations

import importlib.util
import io
import json
import sys
import zipfile
from decimal import Decimal
from pathlib import Path
from typing import Any

import boto3
import pytest
import yaml
from botocore.exceptions import ClientError
from moto import mock_aws

ROOT_DIR = Path(__file__).resolve().parents[2]
LAYER_PYTHON_DIR = ROOT_DIR / "backend" / "layers" / "common" / "python"
FUNCTIONS_DIR = ROOT_DIR / "backend" / "functions"

if str(LAYER_PYTHON_DIR) not in sys.path:
    sys.path.insert(0, str(LAYER_PYTHON_DIR))

from user_data_registry import EXCLUDED_USER_TABLES, USER_DATA_TABLES, USER_S3_PREFIXES  # noqa: E402


def _load_mod(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


jobs_api = _load_mod("f10c_jobs_api", FUNCTIONS_DIR / "jobs_api" / "app.py")
jobs_worker = _load_mod("f10c_jobs_worker", FUNCTIONS_DIR / "jobs_worker" / "app.py")
presign_upload = _load_mod("f10c_presign_upload", FUNCTIONS_DIR / "presign_upload" / "app.py")
review_api = _load_mod("f10c_review_api", FUNCTIONS_DIR / "review_api" / "app.py")
categories_api = _load_mod("f10c_categories_api", FUNCTIONS_DIR / "categories_api" / "app.py")
budgets_api = _load_mod("f10c_budgets_api", FUNCTIONS_DIR / "budgets_api" / "app.py")
warranty_api = _load_mod("f10c_warranty_api", FUNCTIONS_DIR / "warranty_api" / "app.py")
subscriptions_api = _load_mod("f10c_subscriptions_api", FUNCTIONS_DIR / "subscriptions_api" / "app.py")
drafts_api = _load_mod("f10c_drafts_api", FUNCTIONS_DIR / "drafts_api" / "app.py")
user_prefs = _load_mod("f10c_user_prefs", FUNCTIONS_DIR / "user_prefs" / "app.py")
monthly_summary = _load_mod("f10c_monthly_summary", FUNCTIONS_DIR / "monthly_summary" / "app.py")
save_expense = _load_mod("f10c_save_expense", FUNCTIONS_DIR / "save_expense" / "app.py")
mark_uploaded = _load_mod("f10c_mark_uploaded", FUNCTIONS_DIR / "mark_uploaded" / "app.py")
create_warranty_items = _load_mod("f10c_create_warranty_items", FUNCTIONS_DIR / "create_warranty_items" / "app.py")
record_prices = _load_mod("f10c_record_prices", FUNCTIONS_DIR / "record_prices" / "app.py")


class _CfnYamlLoader(yaml.SafeLoader):
    pass


for _tag in ("!Ref", "!Sub", "!GetAtt", "!If", "!Equals", "!Not", "!FindInMap", "!Select", "!Split"):
    _CfnYamlLoader.add_constructor(
        _tag,
        lambda loader, node: (
            loader.construct_scalar(node)
            if isinstance(node, yaml.ScalarNode)
            else loader.construct_sequence(node)
            if isinstance(node, yaml.SequenceNode)
            else loader.construct_mapping(node)
        ),
    )


def _load_template() -> dict[str, Any]:
    return yaml.load((ROOT_DIR / "template.yaml").read_text(encoding="utf-8"), Loader=_CfnYamlLoader)


def _http_event(
    user_id: str,
    path: str,
    *,
    method: str = "GET",
    body: dict[str, Any] | None = None,
    path_params: dict[str, str] | None = None,
) -> dict[str, Any]:
    return {
        "requestContext": {
            "http": {"method": method},
            "authorizer": {"jwt": {"claims": {"sub": user_id, "email": f"{user_id}@example.com"}}},
        },
        "rawPath": path,
        "pathParameters": path_params or {},
        "body": json.dumps(body) if body is not None else "",
    }


def _create_all_tables_and_bucket(ddb: Any, s3: Any, monkeypatch: pytest.MonkeyPatch, bucket_name: str) -> dict[str, str]:
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    table_names: dict[str, str] = {}
    for entry in USER_DATA_TABLES:
        tname = f"ra-test-{entry['logicalName'].lower()}"
        table_names[entry["resourceName"]] = tname
        key_schema = [{"AttributeName": "userId", "KeyType": "HASH"}]
        attr_defs = [{"AttributeName": "userId", "AttributeType": "S"}]
        sk = str(entry.get("sk") or "")
        if sk:
            key_schema.append({"AttributeName": sk, "KeyType": "RANGE"})
            attr_defs.append({"AttributeName": sk, "AttributeType": "S"})
        kwargs: dict[str, Any] = {
            "TableName": tname,
            "KeySchema": key_schema,
            "AttributeDefinitions": attr_defs,
            "BillingMode": "PAY_PER_REQUEST",
        }
        if entry["resourceName"] == "ExpensesTable":
            attr_defs.extend(
                [
                    {"AttributeName": "invoiceDate", "AttributeType": "S"},
                    {"AttributeName": "dupHash", "AttributeType": "S"},
                    {"AttributeName": "vendorKey", "AttributeType": "S"},
                ]
            )
            kwargs["GlobalSecondaryIndexes"] = [
                {
                    "IndexName": "ByDate",
                    "KeySchema": [
                        {"AttributeName": "userId", "KeyType": "HASH"},
                        {"AttributeName": "invoiceDate", "KeyType": "RANGE"},
                    ],
                    "Projection": {"ProjectionType": "ALL"},
                },
                {
                    "IndexName": "ByDupHash",
                    "KeySchema": [
                        {"AttributeName": "userId", "KeyType": "HASH"},
                        {"AttributeName": "dupHash", "KeyType": "RANGE"},
                    ],
                    "Projection": {"ProjectionType": "KEYS_ONLY"},
                },
                {
                    "IndexName": "ByVendorKey",
                    "KeySchema": [
                        {"AttributeName": "userId", "KeyType": "HASH"},
                        {"AttributeName": "vendorKey", "KeyType": "RANGE"},
                    ],
                    "Projection": {"ProjectionType": "ALL"},
                },
            ]
        elif entry["resourceName"] == "PriceObservationsTable":
            attr_defs.append({"AttributeName": "expenseId", "AttributeType": "S"})
            kwargs["GlobalSecondaryIndexes"] = [
                {
                    "IndexName": "ByExpenseId",
                    "KeySchema": [
                        {"AttributeName": "userId", "KeyType": "HASH"},
                        {"AttributeName": "expenseId", "KeyType": "RANGE"},
                    ],
                    "Projection": {"ProjectionType": "KEYS_ONLY"},
                }
            ]
        ddb.create_table(**kwargs)
        monkeypatch.setenv(str(entry["envVar"]), tname)

    s3.create_bucket(Bucket=bucket_name)
    s3.put_bucket_versioning(Bucket=bucket_name, VersioningConfiguration={"Status": "Enabled"})
    monkeypatch.setenv("RECEIPTS_BUCKET", bucket_name)
    monkeypatch.setenv("JOBS_WORKER_FUNCTION_NAME", "ra-test-jobs-worker")
    monkeypatch.setenv("DATA_EXPORTS_PER_USER_PER_DAY", "2")
    monkeypatch.setenv("PACKS_PER_USER_PER_DAY", "5")
    monkeypatch.setenv("ACCOUNT_DELETION_WAIT_SECONDS", "0")
    monkeypatch.setenv("STATE_MACHINE_ARN", "arn:aws:states:us-east-1:123456789012:stateMachine:test")
    return table_names


def _seed_user_across_all_tables(ddb: Any, user_id: str, extra_suffix: str = "") -> None:
    for entry in USER_DATA_TABLES:
        tname = f"ra-test-{entry['logicalName'].lower()}"
        tbl = ddb.Table(tname)
        item: dict[str, Any] = {"userId": user_id, "sampleAmount": Decimal("123.45"), "tag": f"owner-{user_id}"}
        sk = str(entry.get("sk") or "")
        if sk:
            item[sk] = f"sk-{user_id}{extra_suffix}"
        if entry["resourceName"] == "ExpensesTable":
            item["invoiceDate"] = "2026-04-10"
            item["total"] = Decimal("450.50")
            item["vendorName"] = f"Vendor {user_id}"
        if entry["resourceName"] == "UserPrefsTable":
            item["email"] = f"{user_id}@example.com"
            item["reminderOptIn"] = True
        tbl.put_item(Item=item)


def test_registry_covers_every_userid_table_in_template() -> None:
    tpl = _load_template()
    resources = tpl["Resources"]
    template_userid_tables: set[str] = set()
    for name, res in resources.items():
        if res.get("Type") != "AWS::DynamoDB::Table":
            continue
        ks = res.get("Properties", {}).get("KeySchema", [])
        hash_keys = [k["AttributeName"] for k in ks if k.get("KeyType") == "HASH"]
        if "userId" in hash_keys:
            template_userid_tables.add(name)

    registered = {str(e["resourceName"]) for e in USER_DATA_TABLES}
    excluded = set(EXCLUDED_USER_TABLES.keys())
    missing = template_userid_tables - registered - excluded
    assert not missing, f"DynamoDB tables with userId partition key missing from user_data_registry.py: {missing}"

    worker_vars = resources["JobsWorkerFunction"]["Properties"]["Environment"]["Variables"]
    for entry in USER_DATA_TABLES:
        assert entry["envVar"] in worker_vars, f"JobsWorkerFunction missing env var {entry['envVar']}"


@mock_aws
def test_data_export_zip_and_daily_cap_and_isolation(monkeypatch: pytest.MonkeyPatch) -> None:
    ddb = boto3.resource("dynamodb", region_name="us-east-1")
    s3 = boto3.client("s3", region_name="us-east-1")
    _create_all_tables_and_bucket(ddb, s3, monkeypatch, "ra-test-export-bucket")

    _seed_user_across_all_tables(ddb, "user-a")
    _seed_user_across_all_tables(ddb, "user-b")
    s3.put_object(Bucket="ra-test-export-bucket", Key="uploads/user-a/rec-1/original.jpg", Body=b"USER_A_IMG")
    s3.put_object(Bucket="ra-test-export-bucket", Key="uploads/user-b/rec-9/original.jpg", Body=b"USER_B_IMG")
    s3.put_object(Bucket="ra-test-export-bucket", Key="processed/user-a/rec-1/preprocessed.jpg", Body=b"PROC")

    invocations: list[dict[str, Any]] = []

    class _FakeLambda:
        def invoke(self, **kwargs: Any) -> dict[str, Any]:
            invocations.append(json.loads(kwargs["Payload"].decode("utf-8")))
            return {"StatusCode": 202}

    monkeypatch.setattr(jobs_api, "_get_lambda_client", lambda: _FakeLambda())

    res1 = jobs_api.lambda_handler(_http_event("user-a", "/me/data-export", method="GET"), None)
    assert res1["statusCode"] == 202
    job_id_1 = json.loads(res1["body"])["job"]["jobId"]
    assert invocations[-1]["type"] == "DATA_EXPORT"

    # Second concurrent request while QUEUED returns 409 JOB_ALREADY_RUNNING
    res_dup = jobs_api.lambda_handler(_http_event("user-a", "/me/data-export", method="GET"), None)
    assert res_dup["statusCode"] == 409

    # Run worker for job 1
    out1 = jobs_worker.process_job(user_id="user-a", job_id=job_id_1, sleep_fn=lambda _s: None)
    assert out1["status"] == "DONE"

    # User B cannot access User A's job
    foreign_get = jobs_api.lambda_handler(
        _http_event("user-b", f"/jobs/{job_id_1}", method="GET", path_params={"jobId": job_id_1}),
        None,
    )
    assert foreign_get["statusCode"] == 404

    # User A gets presigned URL and completes second export, then 3rd hits daily cap (2/day)
    own_get = jobs_api.lambda_handler(
        _http_event("user-a", f"/jobs/{job_id_1}", method="GET", path_params={"jobId": job_id_1}),
        None,
    )
    assert own_get["statusCode"] == 200
    job_body = json.loads(own_get["body"])["job"]
    assert job_body["downloadUrl"]

    res2 = jobs_api.lambda_handler(_http_event("user-a", "/me/data-export", method="GET"), None)
    assert res2["statusCode"] == 202
    job_id_2 = json.loads(res2["body"])["job"]["jobId"]
    jobs_worker.process_job(user_id="user-a", job_id=job_id_2, sleep_fn=lambda _s: None)

    res3 = jobs_api.lambda_handler(_http_event("user-a", "/me/data-export", method="GET"), None)
    assert res3["statusCode"] == 429
    assert json.loads(res3["body"])["error"]["code"] == "DATA_EXPORT_LIMIT_REACHED"

    # Inspect generated ZIP archive
    result_key = job_body["resultKey"]
    raw_zip = s3.get_object(Bucket="ra-test-export-bucket", Key=result_key)["Body"].read()
    with zipfile.ZipFile(io.BytesIO(raw_zip), "r") as zf:
        assert zf.testzip() is None
        names = set(zf.namelist())
        assert "README.txt" in names
        assert "uploads/rec-1/original.jpg" in names
        assert "uploads/rec-9/original.jpg" not in names
        assert "processed/rec-1/preprocessed.jpg" not in names
        assert "tables/Expenses.json" in names
        assert "tables/UsageCounters.json" not in names
        assert "tables/ReceiptHashes.json" not in names
        assert "tables/ExportJobs.json" not in names

        exp_data = json.loads(zf.read("tables/Expenses.json").decode("utf-8"))
        assert isinstance(exp_data, list)
        assert len(exp_data) == 1
        assert exp_data[0]["userId"] == "user-a"
        # Decimals encoded as strings
        assert exp_data[0]["total"] == "450.50"


@mock_aws
def test_data_delete_locks_writes_resumes_two_pass_and_isolates_other_users(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ddb = boto3.resource("dynamodb", region_name="us-east-1")
    s3 = boto3.client("s3", region_name="us-east-1")
    _create_all_tables_and_bucket(ddb, s3, monkeypatch, "ra-test-delete-bucket")

    cognito_users = {"user-a", "user-b"}
    signed_out: list[str] = []

    class _FakeCognito:
        def admin_user_global_sign_out(self, *, UserPoolId: str, Username: str) -> None:
            signed_out.append(Username)

        def admin_delete_user(self, *, UserPoolId: str, Username: str) -> None:
            if Username not in cognito_users:
                raise ClientError(
                    {"Error": {"Code": "UserNotFoundException", "Message": "Not found"}},
                    "AdminDeleteUser",
                )
            cognito_users.discard(Username)

        def admin_get_user(self, *, UserPoolId: str, Username: str) -> dict[str, Any]:
            if Username not in cognito_users:
                raise ClientError(
                    {"Error": {"Code": "UserNotFoundException", "Message": "Not found"}},
                    "AdminGetUser",
                )
            return {"Username": Username}

    cognito = _FakeCognito()
    pool_id = "us-east-1_TestPool"
    monkeypatch.setenv("COGNITO_USER_POOL_ID", pool_id)
    monkeypatch.setattr(jobs_worker, "_get_cognito_client", lambda: cognito)

    _seed_user_across_all_tables(ddb, "user-a")
    _seed_user_across_all_tables(ddb, "user-b")

    # Seed S3 objects across ALL 4 prefixes, including overwrite versions & a delete marker
    for prefix in USER_S3_PREFIXES:
        s3.put_object(Bucket="ra-test-delete-bucket", Key=f"{prefix}/user-a/item.txt", Body=b"v1")
        s3.put_object(Bucket="ra-test-delete-bucket", Key=f"{prefix}/user-a/item.txt", Body=b"v2")
        s3.put_object(Bucket="ra-test-delete-bucket", Key=f"{prefix}/user-b/item.txt", Body=b"keep-b")
    s3.delete_object(Bucket="ra-test-delete-bucket", Key="uploads/user-a/deleted-marker.txt")

    invocations: list[dict[str, Any]] = []

    class _FakeLambda:
        def invoke(self, **kwargs: Any) -> dict[str, Any]:
            invocations.append(json.loads(kwargs["Payload"].decode("utf-8")))
            return {"StatusCode": 202}

    monkeypatch.setattr(jobs_api, "_get_lambda_client", lambda: _FakeLambda())

    # Wrong confirmation rejected
    bad_del = jobs_api.lambda_handler(
        _http_event("user-a", "/me/data", method="DELETE", body={"confirm": "wrong", "deleteAccount": True}),
        None,
    )
    assert bad_del["statusCode"] == 400

    # Correct confirmation queues deletion and immediately sets write lock
    ok_del = jobs_api.lambda_handler(
        _http_event("user-a", "/me/data", method="DELETE", body={"confirm": "DELETE MY DATA", "deleteAccount": True}),
        None,
    )
    assert ok_del["statusCode"] == 202
    del_job_id = json.loads(ok_del["body"])["job"]["jobId"]

    # Every write route must now return 423 ACCOUNT_DELETING for user-a
    write_checks = [
        presign_upload.lambda_handler(_http_event("user-a", "/receipts/presign", method="POST", body={}), None),
        review_api.lambda_handler(
            _http_event("user-a", "/expenses/exp-1", method="PATCH", path_params={"expenseId": "exp-1"}, body={}),
            None,
        ),
        categories_api.lambda_handler(_http_event("user-a", "/categories", method="POST", body={"name": "Test"}), None),
        budgets_api.lambda_handler(
            _http_event("user-a", "/budgets/Food", method="PUT", path_params={"budgetKey": "Food"}, body={}),
            None,
        ),
        warranty_api.lambda_handler(_http_event("user-a", "/warranty", method="POST", body={}), None),
        subscriptions_api.lambda_handler(_http_event("user-a", "/subscriptions", method="POST", body={}), None),
        drafts_api.lambda_handler(
            _http_event("user-a", "/drafts/d1", method="PATCH", path_params={"id": "d1"}, body={}),
            None,
        ),
        user_prefs.lambda_handler(_http_event("user-a", "/me/prefs", method="PUT", body={}), None),
        monthly_summary.lambda_handler(_http_event("user-a", "/reports/monthly/send", method="POST", body={}), None),
    ]
    for resp in write_checks:
        assert resp["statusCode"] == 423
        assert json.loads(resp["body"])["error"]["code"] == "ACCOUNT_DELETING"

    # Pipeline write Lambdas skip cleanly while deletionInProgress is active
    assert save_expense.lambda_handler({"userId": "user-a", "receiptId": "r1"}, None)["reason"] == "ACCOUNT_DELETING"
    assert (
        create_warranty_items.lambda_handler({"userId": "user-a", "receiptId": "r1"}, None)["reason"]
        == "ACCOUNT_DELETING"
    )
    assert record_prices.lambda_handler({"userId": "user-a", "expenseId": "r1"}, None)["reason"] == "ACCOUNT_DELETING"
    s3_evt = {
        "Records": [{"s3": {"bucket": {"name": "ra-test-delete-bucket"}, "object": {"key": "uploads/user-a/r1/original.jpg"}}}]
    }
    assert mark_uploaded.lambda_handler(s3_evt, None) == {"started": 0, "skipped": 1}

    # Simulate partial checkpoint failure on Budgets table, then resume cleanly!
    real_delete = jobs_worker.delete_user_table_items_batched
    call_counter = {"n": 0}

    def _flaky_delete(table_name: str, uid: str, **kwargs: Any) -> int:
        call_counter["n"] += 1
        if table_name == "ra-test-budgets":
            raise RuntimeError("SIMULATED_TRANSIENT_FAILURE")
        return real_delete(table_name, uid, **kwargs)

    monkeypatch.setattr(jobs_worker, "delete_user_table_items_batched", _flaky_delete)
    fail_res = jobs_worker.process_job(user_id="user-a", job_id=del_job_id, sleep_fn=lambda _s: None)
    assert fail_res["ok"] is False

    partial_job = jobs_api.lambda_handler(
        _http_event("user-a", f"/jobs/{del_job_id}", method="GET", path_params={"jobId": del_job_id}),
        None,
    )
    assert json.loads(partial_job["body"])["job"]["status"] == "FAILED"

    # Restore real deleter and inject a "late in-flight write" during wait callback -> Pass 2 cleans it!
    monkeypatch.setattr(jobs_worker, "delete_user_table_items_batched", real_delete)

    def _late_write_during_wait(_seconds: int) -> None:
        ddb.Table("ra-test-expenses").put_item(
            Item={"userId": "user-a", "expenseId": "late-write", "total": Decimal("9.00")}
        )
        s3.put_object(Bucket="ra-test-delete-bucket", Key="processed/user-a/late.json", Body=b"{}")

    resume_res = jobs_worker.process_job(user_id="user-a", job_id=del_job_id, sleep_fn=_late_write_during_wait)
    assert resume_res["status"] == "DONE"

    # Every registered table has ZERO items for user-a (except active ExportJobs row kept for final status UI)
    for entry in USER_DATA_TABLES:
        tname = f"ra-test-{entry['logicalName'].lower()}"
        tbl = ddb.Table(tname)
        resp_a = tbl.query(KeyConditionExpression=boto3.dynamodb.conditions.Key("userId").eq("user-a"))
        items_a = resp_a.get("Items", [])
        if entry["resourceName"] == "ExportJobsTable":
            assert [it["jobId"] for it in items_a] == [del_job_id]
        else:
            assert items_a == [], f"Expected 0 remaining items in {tname} for user-a, found {items_a}"

        # User B untouched across ALL 17 tables
        resp_b = tbl.query(KeyConditionExpression=boto3.dynamodb.conditions.Key("userId").eq("user-b"))
        assert len(resp_b.get("Items", [])) >= 1, f"User B missing data in {tname}"

    # All S3 objects & versions across ALL 4 prefixes for user-a are gone; user-b intact
    for prefix in USER_S3_PREFIXES:
        vers_a = s3.list_object_versions(Bucket="ra-test-delete-bucket", Prefix=f"{prefix}/user-a/")
        assert not vers_a.get("Versions")
        assert not vers_a.get("DeleteMarkers")
        objs_b = s3.list_objects_v2(Bucket="ra-test-delete-bucket", Prefix=f"{prefix}/user-b/")
        assert objs_b.get("KeyCount", 0) >= 1

    # Cognito user-a deleted; user-b still present
    with pytest.raises(ClientError) as exc_info:
        cognito.admin_get_user(UserPoolId=pool_id, Username="user-a")
    assert exc_info.value.response["Error"]["Code"] == "UserNotFoundException"
    assert cognito.admin_get_user(UserPoolId=pool_id, Username="user-b")["Username"] == "user-b"
