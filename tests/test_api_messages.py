"""Offline: plain messages for a failed raw-data read."""
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

from rca import api as A  # noqa: E402


def test_network_hiccup_gets_a_plain_message_and_other_errors_keep_their_name():
    for name in ("ProxyConnectionError", "EndpointConnectionError", "ConnectTimeoutError", "ReadTimeoutError"):
        msg = A._s3_error(type(name, (Exception,), {})("x"))
        assert "press GENERATE again" in msg and "nothing is wrong with the data" in msg, name
    assert A._s3_error(KeyError("k")).startswith("Parameter data unavailable: KeyError")


def test_list_descriptions_are_crisp_and_keep_the_meaning():
    from rca import service as SV
    p = SV.plain_phrase
    assert p("Spindle not lined up with the tool-change arm or magazine (spindle mounting or orientation)") == "spindle not lined up with the tool-change arm or magazine"
    assert p("Rule does not fit the machine (false alarm): no ATC spindle (lathe, rack forming, washing machine), an axis that always holds more than 5 % current") \
        == "likely false alarm, the rule does not fit this machine"
    assert p("Wrong expected value (calculation problem, not the machine)") == "wrong expected value (calculation problem, not the machine)"
    ins = "The insulation of the spindle motor and its power cable on Fanuc CNC machining centres (mainly the Gurgaon and Manesar powertrain machining shops)"
    assert p(ins) == "insulation of the spindle motor and its power cable"
    assert p("ATC arm does not reach the magazine pot") == "ATC arm does not reach the magazine pot"            # acronyms keep their capitals
    assert p("") == "" and len(p("word " * 60)) <= 82


def test_file_index_keeps_what_the_callers_need():
    """The day-folder index must hand back Key, Size, ETag and LastModified (callers pick the newest file by LastModified)."""
    import datetime as dt
    from rca import params_data as PD
    from rca.config import Settings

    class FakeS3:
        calls = 0

        def list_objects_v2(self, **kw):
            FakeS3.calls += 1
            return {"Contents": [{"Key": kw["Prefix"] + "a.csv", "Size": 5, "ETag": '"e1"', "LastModified": dt.datetime(2026, 12, 1, 5, tzinfo=dt.timezone.utc)},
                                 {"Key": kw["Prefix"] + "b.csv", "Size": 7, "ETag": '"e2"', "LastModified": dt.datetime(2026, 12, 1, 9, tzinfo=dt.timezone.utc)}]}
    import tempfile
    s = Settings()
    s.cache_dir = __import__("pathlib").Path(tempfile.mkdtemp())
    PD._LS_CACHE.clear(); PD._LS_DISK.clear()
    got = PD.ls_files(FakeS3(), s, "bkt", "x/TCH/2026/9/9/")
    assert [g["Key"][-5:] for g in got] == ["a.csv", "b.csv"] and max(got, key=lambda o: o["LastModified"])["Key"].endswith("b.csv")
    PD.ls_files(FakeS3(), s, "bkt", "x/TCH/2026/9/9/")               # an old day is listed once, then served from the index
    assert FakeS3.calls == 1
