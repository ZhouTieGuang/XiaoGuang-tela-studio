from studio.domain import fingerprint as F
from studio.domain.storyboard.templates import PROMPT_REV


def test_frame_fingerprint_deterministic_and_sensitive():
    refs = [{"slot": 1, "asset": "SC01"}, {"slot": 2, "asset": "C01"}]
    fp1 = F.frame_fingerprint(refs, "prompt", params={"seed": 1, "steps": 8})
    fp2 = F.frame_fingerprint(["sc01", {"asset": "C01"}], "prompt", params={"steps": 8, "seed": 1})
    assert fp1 == fp2 and len(fp1) == 16
    assert fp1 != F.frame_fingerprint(refs, "prompt2", params={"seed": 1, "steps": 8})
    assert fp1 != F.frame_fingerprint(list(reversed(refs)), "prompt", params={"seed": 1, "steps": 8})
    assert fp1 != F.frame_fingerprint(refs, "prompt", params={"seed": 2, "steps": 8})
    assert fp1 != F.frame_fingerprint(refs, "prompt", params={"seed": 1, "steps": 8}, prompt_rev="p2")
    assert PROMPT_REV


def test_prev_tail_ref_normalization():
    a = F.normalize_refs([{"type": "prev_tail", "from_shot": "SH01", "asset": "TAIL_SH01", "name": "x"}])
    b = F.normalize_refs([{"asset": "tail_sh01"}])
    assert a == [{"type": "prev_tail", "from_shot": "SH01"}]
    assert b == a


def test_asset_fingerprint():
    fp1 = F.asset_fingerprint("提示词", negative="模糊", style="ink")
    fp2 = F.asset_fingerprint("提示词", style="ink", negative="模糊")
    assert fp1 == fp2
    assert fp1 != F.asset_fingerprint("提示词", negative="模糊", style="real")
    assert fp1 != F.asset_fingerprint("提示词2", negative="模糊", style="ink")
    assert fp1 != F.asset_fingerprint("提示词", negative="水印", style="ink")


def test_is_stale():
    assert F.is_stale("abc", "abc") is False
    assert F.is_stale("abc", "def") is True
    assert F.is_stale("", "def") is False
    assert F.is_stale(None, "def") is False