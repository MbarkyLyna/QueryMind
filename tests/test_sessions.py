from querymind.sessions import SessionStore


def test_keeps_last_n_turns_per_user_and_session():
    s = SessionStore(max_turns=2)
    for i in range(3):
        s.add("a", "sess-0001", f"q{i}", f"sql{i}")
    assert s.get("a", "sess-0001") == [("q1", "sql1"), ("q2", "sql2")]
    assert s.get("b", "sess-0001") == []  # other user cannot read it
    assert s.get("a", None) == []


def test_ttl_expiry():
    s = SessionStore(ttl=-1)
    s.add("a", "sess-0001", "q", "sql")
    assert s.get("a", "sess-0001") == []


def test_bounded_number_of_sessions():
    s = SessionStore(max_sessions=2)
    for i in range(4):
        s.add("a", f"sess-000{i}", "q", "sql")
    assert len(s._data) == 2
