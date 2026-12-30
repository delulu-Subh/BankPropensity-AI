"""Contract tests for the AWS and Render production security templates."""

from __future__ import annotations

import json
from pathlib import Path


def _policy(repository_root: Path, relative_path: str) -> dict:
    path = repository_root / relative_path
    return json.loads(path.read_text(encoding="utf-8"))


def test_application_role_is_limited_to_artifact_prefix_and_key():
    root = Path(__file__).resolve().parents[1]
    policy = _policy(root, "infra/aws/production-app-role-policy.json")
    statements = policy["Statement"]

    resource_arns = [
        resource
        for statement in statements
        for resource in (
            statement["Resource"]
            if isinstance(statement["Resource"], list)
            else [statement["Resource"]]
        )
    ]
    s3_resources = [
        arn for arn in resource_arns if arn.startswith("arn:aws:s3:::")
    ]
    assert all("REPLACE_WITH_ARTIFACT_BUCKET" in arn for arn in s3_resources)
    assert any("bankpropensity-production/*" in arn for arn in s3_resources)
    assert all("REPLACE_WITH_BACKUP_BUCKET" not in arn for arn in s3_resources)

    object_statement = next(
        statement
        for statement in statements
        if statement["Sid"] == "ManageOnlyApplicationObjects"
    )
    assert "s3:DeleteObject" in object_statement["Action"]
    assert "s3:GetObject" in object_statement["Action"]
    assert "s3:PutObject" in object_statement["Action"]


def test_backup_operator_can_restore_artifacts_but_cannot_delete_backup_objects():
    root = Path(__file__).resolve().parents[1]
    policy = _policy(root, "infra/aws/production-backup-operator-policy.json")
    statements = policy["Statement"]

    backup_object = next(
        statement
        for statement in statements
        if statement["Sid"] == "CreateAndReadEncryptedBackupObjects"
    )
    assert "s3:GetObject" in backup_object["Action"]
    assert "s3:PutObject" in backup_object["Action"]
    assert "s3:DeleteObject" not in backup_object["Action"]
    assert (
        "arn:aws:s3:::REPLACE_WITH_BACKUP_BUCKET/bankpropensity-backups/*"
        == backup_object["Resource"]
    )

    artifact_object = next(
        statement
        for statement in statements
        if statement["Sid"] == "ReadAndRestoreApplicationArtifacts"
    )
    assert "s3:DeleteObject" in artifact_object["Action"]


def test_both_bucket_policies_require_tls_and_their_exact_kms_key():
    root = Path(__file__).resolve().parents[1]
    for relative_path, expected_sid in (
        ("infra/aws/artifact-bucket-policy.json", "RequireArtifactKmsKey"),
        ("infra/aws/backup-bucket-policy.json", "RequireBackupKmsKey"),
    ):
        policy = _policy(root, relative_path)
        statements = policy["Statement"]
        assert any(
            statement["Sid"] == "DenyInsecureTransport"
            and statement["Effect"] == "Deny"
            for statement in statements
        )
        assert any(statement["Sid"] == expected_sid for statement in statements)
        assert any(
            statement["Sid"] == "RequireKmsAlgorithm"
            and statement["Condition"]["StringNotEquals"][
                "s3:x-amz-server-side-encryption"
            ] == "aws:kms"
            for statement in statements
        )


def test_render_oidc_trust_is_audienced_and_scoped_to_one_service():
    root = Path(__file__).resolve().parents[1]
    policy = _policy(root, "infra/aws/render-oidc-trust-policy.json")
    statement = policy["Statement"][0]
    condition = statement["Condition"]["StringEquals"]

    assert statement["Action"] == "sts:AssumeRoleWithWebIdentity"
    assert condition["oidc.render.com/REPLACE_WITH_WORKSPACE_ID:aud"] == "sts.amazonaws.com"
    assert condition[
        "oidc.render.com/REPLACE_WITH_WORKSPACE_ID:sub"
    ] == "workspace:REPLACE_WITH_WORKSPACE_ID:environment:default:service:REPLACE_WITH_SERVICE_ID"
    assert "*" not in condition[
        "oidc.render.com/REPLACE_WITH_WORKSPACE_ID:sub"
    ]



def test_monitor_role_is_read_only_to_application_artifacts():
    root = Path(__file__).resolve().parents[1]
    policy = _policy(root, "infra/aws/production-monitor-readonly-policy.json")
    statements = policy["Statement"]

    list_statement = next(
        statement
        for statement in statements
        if statement["Sid"] == "ListOnlyApplicationArtifactPrefix"
    )
    assert list_statement["Action"] == "s3:ListBucket"
    assert list_statement["Condition"]["StringLike"]["s3:prefix"] == [
        "bankpropensity-production",
        "bankpropensity-production/*",
    ]

    object_statement = next(
        statement
        for statement in statements
        if statement["Sid"] == "ReadOnlyApplicationArtifacts"
    )
    assert object_statement["Action"] == "s3:GetObject"
    assert object_statement["Resource"] == (
        "arn:aws:s3:::REPLACE_WITH_ARTIFACT_BUCKET/bankpropensity-production/*"
    )

    kms_statement = next(
        statement
        for statement in statements
        if statement["Sid"] == "DecryptOnlyArtifactKmsKeyThroughS3"
    )
    assert kms_statement["Action"] == "kms:Decrypt"
    assert kms_statement["Condition"]["StringEquals"]["kms:ViaService"] == (
        "s3.ap-southeast-1.amazonaws.com"
    )
    assert all(
        "PutObject" not in str(statement.get("Action", ""))
        and "DeleteObject" not in str(statement.get("Action", ""))
        for statement in statements
    )
    assert all(
        "REPLACE_WITH_BACKUP_BUCKET" not in str(statement.get("Resource", ""))
        for statement in statements
    )
