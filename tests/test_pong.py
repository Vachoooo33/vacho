import io
import random

from vacho import pong


def test_vacho_never_misses_and_scores():
    court = pong.Court(random.Random(3))
    for _ in range(5000):
        court.step()
        assert 0 <= court.x < pong.W and 0 <= court.y < pong.H
    assert court.vacho > 0 and court.data == 0


def test_frame_shape():
    lines = pong.Court(random.Random(1)).frame("Respond.io: página 10")
    assert lines[0].startswith(" VACHO") and len(lines) == pong.H + 4
    assert all(len(ln) == pong.W + 2 for ln in lines[1:-1])


def test_no_game_outside_a_terminal(capsys):
    buf = io.StringIO()  # not a TTY
    with pong.Pong(stream=buf):
        pong.progress("hola")
    assert buf.getvalue() == "" and "hola" in capsys.readouterr().err


def test_game_draws_and_takes_progress():
    buf = io.StringIO()
    with pong.Pong(stream=buf, enabled=True) as p:
        pong.progress("página 10")
        assert p.status == "página 10"
        import time
        time.sleep(0.25)
    assert "VACHO" in buf.getvalue() and pong._current is None
