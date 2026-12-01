import sqlite3

from easel import gateway_questions as gateway


def test_migrated_profile_identity_precedes_legacy_file(tmp_path, monkeypatch):
    database = tmp_path / "client" / "credentials.sqlite"
    database.parent.mkdir()
    with sqlite3.connect(database) as con:
        con.execute("CREATE TABLE device_identities "
                    "(identity_key TEXT, device_id TEXT, public_key_pem TEXT, private_key_pem TEXT)")
        con.executemany("INSERT INTO device_identities VALUES (?, ?, ?, ?)", [
            ("node", "other", "other-pub", "other-private"),
            ("primary", "cli", "pub", "private"),
        ])
    monkeypatch.setattr(gateway, "_DEVICE_CACHE", None)
    monkeypatch.setattr(gateway, "CLIENT_CREDENTIAL_DB", database)
    monkeypatch.setattr(gateway, "_raw_pubkey_b64url", lambda pem: "raw-" + pem)
    monkeypatch.setattr(gateway, "_load_device_from_file", lambda: {"device_id": "old"})
    assert gateway._load_device() == {
        "device_id": "cli", "private_key_pem": "private", "public_key": "raw-pub", "token": "",
    }


def test_missing_client_store_falls_back_without_creating_database(tmp_path, monkeypatch):
    database = tmp_path / "credentials.sqlite"
    monkeypatch.setattr(gateway, "_DEVICE_CACHE", None)
    monkeypatch.setattr(gateway, "CLIENT_CREDENTIAL_DB", database)
    monkeypatch.setattr(gateway, "_load_device_from_file", lambda: {"device_id": "legacy"})
    assert gateway._load_device() == {"device_id": "legacy"}
    assert not database.exists()
