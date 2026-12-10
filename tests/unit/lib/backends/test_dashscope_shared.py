from lib.backends.dashscope_shared import (
    extract_billing_duration,
)


class TestExtractors:
    def test_extract_billing_duration(self):
        assert extract_billing_duration({"usage": {"duration": 15}}) == 15
        assert extract_billing_duration({"usage": {"duration": 4.8}}) == 5
        assert extract_billing_duration({"usage": {"duration": "10"}}) == 10

    def test_extract_billing_duration_half_up_not_bankers(self):
        assert extract_billing_duration({"usage": {"duration": 4.5}}) == 5
        assert extract_billing_duration({"usage": {"duration": 2.5}}) == 3
        assert extract_billing_duration({"usage": {"duration": "7.5"}}) == 8

    def test_extract_billing_duration_missing(self):
        assert extract_billing_duration({"usage": {}}) is None
        assert extract_billing_duration({}) is None
        assert extract_billing_duration({"usage": {"duration": "abc"}}) is None

    def test_extract_billing_duration_non_positive_falls_back(self):
        assert extract_billing_duration({"usage": {"duration": 0}}) is None
        assert extract_billing_duration({"usage": {"duration": -3}}) is None
        assert extract_billing_duration({"usage": {"duration": 0.3}}) is None

    def test_extract_billing_duration_over_limit_falls_back(self):
        assert extract_billing_duration({"usage": {"duration": 86401}}) is None
        assert extract_billing_duration({"usage": {"duration": 1e100}}) is None
        assert extract_billing_duration({"usage": {"duration": 86400.4}}) is None
        assert extract_billing_duration({"usage": {"duration": 86400}}) == 86400

    def test_extract_billing_duration_non_dict_usage(self):
        assert extract_billing_duration({"usage": [1, 2]}) is None
        assert extract_billing_duration({"usage": "oops"}) is None
