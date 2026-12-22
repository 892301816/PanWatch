"""扶摇 dump 缓存必须在远端发布新 release 后刷新，否则新交易日永远拿不到数据。"""

from __future__ import annotations

from src.platform.dataset.providers import fuyao


class _FakeClient:
    def __init__(self) -> None:
        self.release = "20261221"
        self.downloads: list[str] = []

    def dump_download_url(self, kind: str) -> dict:
        return {"presigned_url": f"https://example.test/releases/{self.release}/{kind}.parquet"}

    def download_dump(self, kind: str, dest):
        self.downloads.append(dest.name)
        dest.write_bytes(b"fake")
        return dest


def test_small_dump_refreshes_when_release_changes(tmp_path, monkeypatch):
    monkeypatch.setattr(fuyao, "cache_dir", lambda _name: tmp_path)
    provider = fuyao.FuyaoDailyProvider({})
    client = _FakeClient()
    provider._get_client = lambda: client  # type: ignore[method-assign]

    first = provider._ensure_dump_path("daily-k-10d", "daily_k_10d")
    assert first.name == "daily_k_10d__20261221.parquet"
    assert client.downloads == ["daily_k_10d__20261221.parquet"]

    # 同一 release 不重复下载
    assert provider._ensure_dump_path("daily-k-10d", "daily_k_10d") == first
    assert len(client.downloads) == 1

    # 远端发布新 release：重新下载、清理旧文件，并丢弃内存里的旧 DataFrame
    provider._small_dump["daily-k-10d"] = object()  # type: ignore[assignment]
    provider._small_dump_path["daily-k-10d"] = first
    client.release = "20261222"
    second = provider._ensure_dump_path("daily-k-10d", "daily_k_10d")
    assert second.name == "daily_k_10d__20261222.parquet"
    assert client.downloads[-1] == "daily_k_10d__20261222.parquet"
    assert not first.exists()
    assert "daily-k-10d" not in provider._small_dump
    assert "daily-k-10d" not in provider._small_dump_path
