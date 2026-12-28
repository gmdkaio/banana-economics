"""Validate data/btd6_hard.json invariants against BTD6 Hard-mode rules."""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BTD6_PATH = ROOT / "data" / "btd6_hard.json"


def round_to_nearest_5(val: float) -> int:
    """BTD6 scales Medium prices by 1.08x for Hard and rounds to the nearest 5."""
    return int(round(val / 5.0) * 5)


def main() -> None:
    data = json.loads(BTD6_PATH.read_text(encoding="utf-8"))
    assert data["difficulty"] == "Hard"
    assert data["monkey_knowledge"] is False
    assert data["hard_price_multiplier"] == 1.08

    base_med = data["base_tower"]["cost_medium"]
    base_hard = data["base_tower"]["cost_hard"]
    assert base_hard == round_to_nearest_5(base_med * 1.08), (
        f"Base Hard price {base_hard} != round5({base_med}*1.08)"
    )

    for path_key in ("top", "middle", "bottom"):
        tiers = data["paths"][path_key]["tiers"]
        assert [t["tier"] for t in tiers] == [1, 2, 3, 4, 5], f"Missing tiers in {path_key}"
        cum_hard = base_hard
        for t in tiers:
            expected_hard = round_to_nearest_5(t["cost_medium"] * 1.08)
            assert t["cost_hard"] == expected_hard, (
                f"{path_key} T{t['tier']} {t['name']}: hard={t['cost_hard']} != {expected_hard}"
            )
            cum_hard += t["cost_hard"]
            assert t["cumulative_cost_hard"] == cum_hard, (
                f"{path_key} T{t['tier']} {t['name']}: cum={t['cumulative_cost_hard']} != {cum_hard}"
            )
            assert 0.0 < t["sellback_rate"] <= 0.85

    # Validate optimal crosspaths
    pure_lookup = {
        (pkey, t["tier"]): t["cumulative_cost_hard"]
        for pkey in ("top", "middle", "bottom")
        for t in data["paths"][pkey]["tiers"]
    }
    xp_list = data.get("optimal_crosspaths", [])
    assert len(xp_list) == 9, f"Expected 9 optimal crosspaths, got {len(xp_list)}"
    for xp in xp_list:
        main_cum = pure_lookup[(xp["path"], xp["tier"])]
        assert xp["cumulative_cost_hard"] == main_cum + xp["crosspath_cost_hard"], (
            f"Crosspath {xp['code']}: cum={xp['cumulative_cost_hard']} != {main_cum} + {xp['crosspath_cost_hard']}"
        )
        assert 0.0 < xp["sellback_rate"] <= 0.85

    print(
        f"PASS {BTD6_PATH.relative_to(ROOT)} "
        f"(patch {data['patch_version']}, 15 pure upgrades + {len(xp_list)} optimal crosspaths validated)"
    )


if __name__ == "__main__":
    main()
