"""接力候选池：龙头标签只在候选日与题材版图交易日一致时附加。"""

from datetime import datetime

from src.modules.screener import api, candidates, desk, desk_rounds, pullback_reversal, theme_atlas


def _fake_pool(day: str) -> dict:
    return {
        "trade_date": day,
        "observation_date": "2026-12-28",
        "yijiner": [{"symbol": "002580", "name": "圣阳股份", "score": 80}],
        "erjinsan": [],
        "weak_to_strong": [],
        "weak_pullback": [],
        "groups": [
            {
                "key": "881281.TI/erjinsan/1",
                "theme": "电池",
                "theme_code": "881281.TI",
                "candidates": ["002580"],
                "members": [
                    {"symbol": "002580", "name": "圣阳股份"},
                    {"symbol": "688778", "name": "厦钨新能"},
                ],
            }
        ],
    }


def test_candidates_attach_leader_tags_for_same_day_and_skip_other_days(monkeypatch):
    atlas = {
        "trade_date": "2026-12-25",
        "items": [
            {
                "code": "881281.TI",
                "name": "电池",
                "streak_leaders": [{"ticker": "002580", "thscode": "002580.SZ"}],
                "rising_leaders": [
                    {
                        "ticker": "688778",
                        "thscode": "688778.SH",
                        "rising_rank": 1,
                        "change_5d_pct": 16.03,
                    }
                ],
                "hot_leaders": [
                    {
                        "ticker": "002580",
                        "thscode": "002580.SZ",
                        "hot_theme_rank": 1,
                        "hot_rank": 70,
                    }
                ],
            }
        ],
    }
    monkeypatch.setattr(desk, "freeze", _fake_pool)
    monkeypatch.setattr(desk, "local_now", lambda: datetime(2026, 12, 26, 10, 0))
    monkeypatch.setattr(api.auction, "snapshot_map", lambda _: {})
    monkeypatch.setattr(candidates, "with_auction", lambda row, observation, snaps: dict(row))
    monkeypatch.setattr(candidates, "available_days", lambda _: [])
    monkeypatch.setattr(desk_rounds, "candidate_changes", lambda pool, now: {})
    monkeypatch.setattr(pullback_reversal, "auction_status", lambda *_: "")
    monkeypatch.setattr(theme_atlas, "get_theme_atlas", lambda: atlas)

    latest = api.get_candidates(date="2026-12-25")
    assert latest["leader_tags_date"] == "2026-12-25"
    assert latest["yijiner"][0]["leader_tags"] == [
        {"kind": "streak", "label": "连板龙头"},
        {"kind": "hot", "label": "人气龙头1", "rank": 1},
    ]
    members = latest["groups"][0]["members"]
    assert members[0]["leader_tags"] == latest["yijiner"][0]["leader_tags"]
    assert members[1]["leader_tags"] == [
        {"kind": "rising", "label": "领涨龙头1", "rank": 1}
    ]

    historical = api.get_candidates(date="2026-12-24")
    assert historical["leader_tags_date"] is None
    assert historical["yijiner"][0]["leader_tags"] == []
    assert all(member["leader_tags"] == [] for member in historical["groups"][0]["members"])


def test_strong_peers_attach_leader_tags_for_matching_day(monkeypatch):
    monkeypatch.setattr(
        desk,
        "strong_peers",
        lambda date, theme, excluded, limit, observe: [
            {"symbol": "688778", "name": "厦钨新能", "change_pct": 9.03}
        ],
    )
    monkeypatch.setattr(
        theme_atlas,
        "get_theme_atlas",
        lambda: {
            "trade_date": "2026-12-25",
            "items": [
                {
                    "rising_leaders": [
                        {"ticker": "688778", "thscode": "688778.SH", "rising_rank": 1}
                    ],
                    "hot_leaders": [],
                    "streak_leaders": [],
                }
            ],
        },
    )
    result = api.get_desk_strong_peers(
        date="2026-12-25",
        theme="881281.TI",
        exclude="",
        observe=None,
        limit=8,
    )
    assert result["items"][0]["leader_tags"] == [
        {"kind": "rising", "label": "领涨龙头1", "rank": 1}
    ]
