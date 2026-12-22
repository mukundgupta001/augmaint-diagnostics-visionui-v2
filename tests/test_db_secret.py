"""UAT database login: the Augmaint secret map holds one connection string per vendor (no real secret is read)."""
import json
import sys
import types

from rca import db as DB


def _fake_boto(secret: dict, seen: list):
    def client(name):
        def get_secret_value(SecretId):
            seen.append(SecretId)
            return {"SecretString": json.dumps(secret)}
        return types.SimpleNamespace(get_secret_value=get_secret_value)
    return types.SimpleNamespace(client=client)


def test_vendor_connection_string(monkeypatch):
    seen = []
    monkeypatch.setitem(sys.modules, "boto3", _fake_boto({"msil": "postgresql://ro_user:p%40ss@db.example:5433/augmaint"}, seen))
    monkeypatch.delenv("RDS_SECRET_NAME", raising=False)
    monkeypatch.setenv("AUGMAINT_DB_SECRET_MAP_READONLY", "msil_qa_augmaint_readonlydbsecretmap")
    DB._SECRET.clear()
    s = dict(DB._db_secret())
    DB._SECRET.clear()
    assert seen == ["msil_qa_augmaint_readonlydbsecretmap"]
    assert (s["host"], s["port"], s["username"], s["password"], s["dbname"]) == ("db.example", 5433, "ro_user", "p@ss", "augmaint")


def test_plain_rds_secret(monkeypatch):
    seen = []
    monkeypatch.setitem(sys.modules, "boto3", _fake_boto({"host": "h", "port": 5432, "username": "u", "password": "x", "dbname": "d"}, seen))
    monkeypatch.setenv("RDS_SECRET_NAME", "my-secret")
    DB._SECRET.clear()
    s = dict(DB._db_secret())
    DB._SECRET.clear()
    assert seen == ["my-secret"] and s["host"] == "h" and s["dbname"] == "d"
