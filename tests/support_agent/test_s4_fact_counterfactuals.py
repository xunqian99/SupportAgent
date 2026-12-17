"""Paired defaults and contrastive evidence, kept separate from product code."""

import json

import pytest

from .test_s4_rag_v3 import publish

PAIRS = [
    ("alarm_buzzer ¶\n\nDefault: Enabled. If false, alarms are silent.",
     "alarm_buzzer 默认启用", "alarm_buzzer 默认禁用"),
    ("# light_sensor\n\nDefault: False. Set to true for mobile displays.",
     "light_sensor 默认为 false", "light_sensor 默认为 true"),
    ("signalCheck defaults to off.", "signalCheck 默认关闭", "signalCheck 默认开启"),
    ("frame_pool 默认值为 48。示例中设为 64。", "frame_pool 默认为 48", "frame_pool 默认为 64"),
    ("The default alert_window is 17 days. Expiry is 17 hours.",
     "alert_window 默认为 17 天", "alert_window 默认为 17 小时"),
    ("render.budget ¶\n\nDefault: 240 ms. Ceiling: 240 seconds.",
     "render.budget 默认为 240 毫秒", "render.budget 默认为 240 秒"),
    ("bin_count ¶\nDefault: 22.\nrack_count ¶\nDefault: 11.",
     "bin_count 默认值为 22", "bin_count 默认值为 11"),
    ("sensor_scale ¶\nDefault: 1.125. Example: 1.12.",
     "sensor_scale 默认值为 1.125", "sensor_scale 默认值为 1.12"),
    ("Use --quiet to suppress printing.", "可用 --quiet 抑制输出", "必须使用 --quiet 抑制输出"),
    ("cache_refresh was added in version 4.2.", "cache_refresh 在 4.2 引入", "cache_refresh 在 4.1 引入"),
    ("queue_pause (bool) – If true (default value), hold the queue.",
     "queue_pause 默认开启", "queue_pause 默认关闭"),
    ("device_probe ¶\nDefault: None. Use false for testing.",
     "device_probe 默认为 None", "device_probe 默认为 false"),
]


@pytest.mark.parametrize("source,accepted,rejected", PAIRS)
async def test_single_change_can_reverse_the_verdict(source, accepted, rejected):
    for statement, expected in [(accepted, True), (rejected, False)]:
        text, quotes = await publish(statement + " [D1.1]", source)
        assert bool(quotes) is expected and (statement in text) is expected


@pytest.mark.parametrize("source", [
    "lane_filter ¶\nDefault: Enabled if the vehicle is stationary.",
    "lane_filter ¶\nDefault: Enabled since version 3.1.",
    "lane_filter ¶\nDefault: Enabled (only in manual mode).",
    "lane_filter ¶\nExample: lane_filter=true.",
    "lane_filter ¶\nDefault: Enabled. Default: Disabled.",
    "lane_filter ¶\nDefault: Disabled. If true, change lanes automatically.",
    "lane_filter ¶\nDefault: 1.",
    "other_filter ¶\nDefault: Enabled. An example uses lane_filter.",
])
async def test_unsupported_unconditional_declarations(source):
    draft = json.dumps(dict(subject="lane_filter", relation="default_value", value=True, evidence="D1.1"))
    for statement in (draft, "lane_filter 默认为 true [D1.1]"):
        _, quotes = await publish(statement, source)
        assert not quotes
