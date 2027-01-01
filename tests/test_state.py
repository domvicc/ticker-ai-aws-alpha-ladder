"""The saved files in S3, the sign-in and the exit code. No connection."""

from io import BytesIO
import os
import sys

from botocore.exceptions import ClientError
import pytest

from alpha_ladder import __main__ as cli
from alpha_ladder import broker, forward, orders, state
from tests.test_orders import CONFIG, TRADING, FakeAlpaca, Refused, trade

ROW = dict.fromkeys(orders.FIELDS, "") | {"symbol": "AAA", "shares": 5.0, "estimate": 1.0, "filled": 0.0, "price": 0.0}


class FakeS3:
    """Conditional writes as S3 does them."""

    class exceptions:
        class NoSuchKey(Exception):
            pass

    def __init__(self):
        self.files, self.count = {}, 0

    def get_object(self, Bucket, Key):
        if (Bucket, Key) not in self.files:
            raise self.exceptions.NoSuchKey
        content, tag = self.files[Bucket, Key]
        return {"Body": BytesIO(content), "ETag": tag}

    def put_object(self, Bucket, Key, Body, IfMatch=None, IfNoneMatch=None):
        now = self.files.get((Bucket, Key), (None, None))[1]
        if (IfNoneMatch and now) or (IfMatch and IfMatch != now):
            raise ClientError({"Error": {"Code": "PreconditionFailed"}}, "PutObject")
        self.count += 1
        self.files[Bucket, Key] = Body, f'"{self.count}"'
        return {"ETag": f'"{self.count}"'}


def folder(client):
    return state.S3Folder("s3://bucket/models/ladder/", client=client)


def test_record_and_log_survive_in_s3():
    client = FakeS3()
    store = folder(client)
    assert orders.load(store) == [] and forward.load(store) == (None, [])
    for _ in range(2):   # the second save replaces the first
        orders.save([ROW], store)
        forward.save("2027-01-04", [trade()], store)
    assert {key for _, key in client.files} == {f"models/ladder/{name}" for name in ("orders.csv", "trades.csv", "started.txt")}
    assert orders.load(folder(client)) == [ROW]
    started, rows = forward.load(folder(client))
    assert started == "2027-01-04" and rows[0]["symbol"] == "AAA"


def test_of_two_runs_at_once_only_one_can_order():
    client, alpaca = FakeS3(), FakeAlpaca()
    first, second = folder(client), folder(client)
    ledgers = orders.load(first), orders.load(second)
    assert cli.send_orders(alpaca, ledgers[0], [trade()], True, CONFIG, TRADING, False, first) == []
    before = len(alpaca.placed)
    problems = cli.send_orders(alpaca, ledgers[1], [trade()], True, CONFIG, TRADING, False, second)
    assert before and len(alpaca.placed) == before and "another run" in problems[0]


def test_a_file_is_never_replaced_unread():
    with pytest.raises(RuntimeError, match="must be read"):
        orders.save([], folder(FakeS3()))


def test_a_log_without_its_start_date_is_refused(tmp_path):
    store = state.Folder(tmp_path)
    forward.save("2027-01-04", [trade()], store)
    (tmp_path / "started.txt").unlink()
    with pytest.raises(RuntimeError, match="started.txt is missing"):
        forward.load(store)


def test_refused_and_rejected_orders_need_attention(tmp_path):
    store, alpaca = state.Folder(tmp_path), FakeAlpaca()
    alpaca.problem["AAA"] = Refused("no")
    ledger = []
    problems = cli.send_orders(alpaca, ledger, [trade()], True, CONFIG, TRADING, False, store)
    assert len(problems) == 1 and "REFUSED" in problems[0]
    row = ROW | {"signal_date": "", "side": "buy", "at": "open", "session": "2027-01-05", "status": "rejected"}
    assert len(orders.rejected([row], "2027-01-05")) == 1
    assert orders.rejected([row], "2027-01-06") == [] == orders.rejected([row, row | {"status": "accepted"}], "2027-01-05")


@pytest.mark.parametrize("arguments, code", [(["daily"], True), (["daily", "--preview"], False)])
def test_a_problem_ends_daily_with_an_error(monkeypatch, arguments, code):
    monkeypatch.setattr(sys, "argv", ["alpha_ladder", *arguments])
    monkeypatch.setattr(sys.stdout, "reconfigure", lambda **_: None, raising=False)
    monkeypatch.setattr(cli, "run_daily", lambda *_: ["STOPPED: no money"])
    if code:
        with pytest.raises(SystemExit, match="STOPPED: no money"):   # text as the exit code makes Python return 1
            cli.main()
    else:
        cli.main()


def test_the_role_signs_in_when_running_in_aws(monkeypatch):
    for name in (*cli.IN_AWS, "AWS_PROFILE"):
        monkeypatch.delenv(name, raising=False)
    assert cli.default_profile() == "dgai-ticker-ai"
    monkeypatch.setenv("AWS_CONTAINER_CREDENTIALS_RELATIVE_URI", "/x")
    assert cli.default_profile() is None
    import ticker_ai_alpaca

    monkeypatch.setattr(ticker_ai_alpaca, "connect", lambda mode: mode)
    monkeypatch.setenv("AWS_REGION", "")
    monkeypatch.setenv("AWS_PROFILE", "left-over")
    assert broker.connect(None, "us-east-2") == "paper"
    assert "AWS_PROFILE" not in os.environ and os.environ["AWS_REGION"] == "us-east-2"
