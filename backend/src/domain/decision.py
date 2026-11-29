"""Handoff criterion for 蒸汽计量通道裁剪."""


RULE = {"metric": 'max_final_vif', "operator": '<=', "threshold": 5,
        "success_action": 'publish_steam_channel_set', "fallback_action": 'retest_meter_correspondence'}


def handoff(result):
    value = result["metrics"][RULE["metric"]]
    eligible = value <= RULE["threshold"]
    return {
        **RULE, "observed": value, "eligible": eligible,
        "action": RULE["success_action"] if eligible else RULE["fallback_action"],
        "review_ids": [row["id"] for row in result["records"] if row["review"]],
    }
