def test_get_user_uses_parameter(client):
    assert client.get("/users?name=alice").json == {"name": "alice", "role": "admin"}
    assert client.get("/users?name=' OR '1'='1").status_code == 404


def test_read_note_rejects_traversal(client):
    assert client.get("/notes/welcome.txt").status_code == 200
    assert client.get("/notes/..%2Fapp.py").status_code == 404
