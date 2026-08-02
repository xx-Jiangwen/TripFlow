from src.chat_session import ChatSession, get_or_create_session


def test_new_session_has_id():
    session = get_or_create_session()
    assert session.session_id.startswith("sess_")
    assert len(session.messages) == 0


def test_get_existing_session():
    session = get_or_create_session()
    same = get_or_create_session(session.session_id)
    assert same.session_id == session.session_id


def test_add_message():
    session = get_or_create_session()
    session.add_message("user", "hello")
    session.add_message("assistant", "hi")
    assert len(session.messages) == 2
    assert session.messages[0].role == "user"


def test_get_context_empty():
    session = get_or_create_session()
    assert session.get_context() == ""


def test_get_context_with_messages():
    session = get_or_create_session()
    for i in range(6):
        session.add_message("user", f"query_{i}")
        session.add_message("assistant", f"answer_{i}")
    ctx = session.get_context()
    # 应该只有最近5轮（10条）
    assert "query_0" not in ctx
    assert "query_1" in ctx