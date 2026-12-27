def test_chat_requires_login(client):
    resp = client.post("/chat", json={"workspace_id": "w", "message": "hi"})
    assert resp.status_code == 401


def test_signup_rejects_bad_email_and_short_password(client):
    bad_email = client.post("/auth/signup", json={"email": "nope", "password": "longenough1"})
    short_pw = client.post("/auth/signup", json={"email": "a@b.co", "password": "short"})
    assert bad_email.status_code == 400
    assert short_pw.status_code == 400


def test_state_changing_request_from_foreign_origin_is_blocked(client):
    resp = client.post("/auth/logout", headers={"Origin": "https://evil.example"})
    assert resp.status_code == 403
