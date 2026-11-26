"""Quick checks for the parsing logic.  Run:  python -m pytest -q  (or python tests/test_parsing.py)"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.router import (has_dsl_data, js_objects, login_page_lock, page_token,  # noqa: E402
                        parse_device_info, parse_dsl_page)

# Shaped like the real dslinfo.asp (values made up)
DSL_PAGE = r'''
<script>
function DSLInfo(domain,Status,UpstreamCurrRate,DownstreamCurrRate) { }
var a = new Array(new DSLInfo("InternetGatewayDevice.WANDevice.1.WANDSLInterfaceConfig","Up","20480","84911","40973","87785","218","92","G\x2e993\x2e5","Vdsl2\x5fVectoring","379","217","28","136","3600","1","1","511","ALL","Interleaved","4","5","0","11","133","40"),null);
var b = new Array(new DSLInfoTEST("InternetGatewayDevice.WANDevice.1.WANDSLInterfaceConfig.Stats.Total","3","12","6","17290"),null);
var c = new Array(new DSLInfoSNR("InternetGatewayDevice.WANDevice.1.WANDSLInterfaceConfig","218","94"),null);
</script>
<input type="hidden" name="onttoken" id="hwonttoken" value="abc123">
'''

INFO_PAGE = r'''new stDeviceInfo("InternetGatewayDevice.DeviceInfo","SN1","3B1A\x2eC","V500R023C00SPC310","DN8245X6\x2d10","HWTC","2025","E4\x3aDC","OptiXstar\x20DN8245X6\x2d10\x20Home\x20Gateway","x","")'''


def test_parse_dsl_page():
    s = parse_dsl_page(DSL_PAGE, now=1_000_000)
    assert s.is_up and s.status == "Up"
    assert s.ds_rate == 84.9 and s.us_rate == 20.5
    assert s.ds_max == 87.8 and s.us_max == 41.0
    assert s.ds_att == 21.7 and s.us_att == 37.9
    assert s.ds_nm == 9.4 and s.us_nm == 21.8  # from DSLInfoSNR, as the box's page shows
    assert s.uptime_s == 3600 and s.reset_ts == 1_000_000 - 3600
    assert (s.crc_ds, s.crc_us, s.fec_ds, s.fec_us) == (12, 3, 17290, 6)
    assert s.standard == "G.993.5" and s.profile == "Vdsl2_Vectoring"


def test_line_down_has_no_reset_time():
    down = DSL_PAGE.replace('"Up","20480"', '"NoSignal","0"')
    s = parse_dsl_page(down, now=1_000_000)
    assert not s.is_up and s.reset_ts is None


def test_db_scale_db():
    s = parse_dsl_page(DSL_PAGE.replace('"379","217"', '"37.9","21.7"'), db_scale="db")
    assert s.ds_att == 21.7


def test_login_page_is_not_data():
    assert not has_dsl_data("<html><script>var LoginTimes = '1';</script></html>")
    assert has_dsl_data(DSL_PAGE)


def test_helpers():
    assert page_token(DSL_PAGE) == "abc123"
    assert parse_device_info(INFO_PAGE)["model_name"] == "DN8245X6-10"
    assert parse_device_info(INFO_PAGE)["description"] == "OptiXstar DN8245X6-10 Home Gateway"
    assert js_objects(r'new X("a\"b","c")', "X") == [['a"b', "c"]]
    assert login_page_lock("var LoginTimes = '2';\nvar LockLeftTime = '0';") == (2, 0)
    assert login_page_lock("var LoginTimes = '0';\nvar LockLeftTime = '1';") == (0, 1)


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
