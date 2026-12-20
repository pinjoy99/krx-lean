"""A simulated Kiwoom Securities 모의투자 REST API server for tests of klean's KIWOOM-PAPER broker:
the endpoints klean uses, with the same paths, api-ids, headers and field names (numbers as
zero-padded text, prices signed, codes with an "A" prefix where Kiwoom adds one), a paper account
in memory, and two test-only endpoints. No Kiwoom account or key is involved.

    python tests/fake_kiwoom.py --port 18081 [--cash 100000000] [--data WORKSPACE/data]

Like Kiwoom's web firewall, it answers an HTML "400 Bad Request" to a request whose User-Agent
starts with "Python-urllib". Test endpoints: POST /fake/open {"date": "2026-10-02"} fills every
waiting order at that day's open; GET /fake/state shows the account, the orders and every call.
Prices: a day in the workspace's daily files is served as it is; a later day is made up from the
last close (open +1%, close +2%), like a day KRX hasn't published yet.
"""

from __future__ import annotations

import argparse
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from fake_kis import FakeKis, Server      # the same prices and fills as the simulated KIS server

ACCOUNT = "8123456711"
PAGE = 2                     # rows per page of the order list, so paging gets tested


def z(value: float, width: int = 15) -> str:
    """Kiwoom's zero-padded number: 100000000 -> "000000100000000"."""
    return f"{int(round(value)):0{width}d}"


def signed(value: float) -> str:
    """A price with the day's direction, as Kiwoom sends it: "+70100"."""
    return f"+{int(round(value))}"


class FakeKiwoom(FakeKis):
    def __init__(self, cash: float = 100_000_000, data: Path | None = None):
        super().__init__(cash, data)
        self.cancels: list[dict] = []

    def answer(self, api_id: str, body: dict) -> tuple[dict, list | None, str]:
        """(answer, the list to page or None, the list's field name)."""
        ok = {"return_code": 0, "return_msg": "정상적으로 처리되었습니다"}
        if api_id == "ka00001":
            return {**ok, "acctNo": ACCOUNT}, None, ""
        if api_id == "kt00001":
            return {**ok, "entr": z(self.cash), "d2_entra": z(self.cash), "ord_alow_amt": z(self.cash)}, None, ""
        if api_id == "kt00018":
            rows = [{"stk_cd": "A" + c, "stk_nm": f"STOCK {c}", "rmnd_qty": z(h["quantity"]), "pur_pric": z(h["average_price"]),
                     "cur_prc": z(h["price"]), "trde_able_qty": z(h["quantity"])}
                    for c, h in sorted(self.holdings.items()) if h["quantity"]]
            value = sum(h["quantity"] * h["price"] for h in self.holdings.values())
            return {**ok, "tot_evlt_amt": z(value), "prsm_dpst_aset_amt": z(self.cash + value)}, rows, "acnt_evlt_remn_indv_tot"
        if api_id == "ka10081":
            bar = self.bar(body["stk_cd"], body["base_dt"])
            rows = [{"dt": body["base_dt"], "open_pric": signed(bar["open"]), "high_pric": signed(bar["high"]),
                     "low_pric": signed(bar["low"]), "cur_prc": signed(bar["close"]), "trde_qty": str(int(bar["volume"]))}] if bar else []
            return {**ok, "stk_cd": body["stk_cd"], "stk_dt_pole_chart_qry": rows}, None, ""
        if api_id == "kt00007":
            rows = []
            for o in self.orders:
                if o["date"] and o["date"] != body.get("ord_dt"):
                    continue
                left = o["quantity"] - o.get("filled", 0) if o["status"] == "waiting" else 0
                rows.append({"ord_no": o["odno"], "stk_cd": "A" + o["code"], "io_tp_nm": "현금매수" if o["buy"] else "현금매도",
                             "ord_qty": z(o["quantity"], 10), "cntr_qty": z(o.get("filled", 0), 10),
                             "cntr_uv": z(o.get("fill_price", 0), 10), "ord_remnq": z(left, 10), "mdfy_cncl": "",
                             "ori_ord": "0000000", "acpt_tp": "접수", "ord_uv": z(o["limit"] or 0, 10)})
            for c in self.cancels:
                if c["date"] == body.get("ord_dt") or not c["date"]:
                    rows.append({"ord_no": c["ord_no"], "stk_cd": "A" + c["code"], "io_tp_nm": "현금매수취소",
                                 "ord_qty": z(c["quantity"], 10), "cntr_qty": z(0, 10), "cntr_uv": z(0, 10),
                                 "ord_remnq": z(0, 10), "mdfy_cncl": "취소", "ori_ord": c["ori_ord"], "acpt_tp": "확인"})
            return ok, rows, "acnt_ord_cntr_prps_dtl"
        if api_id in ("kt10000", "kt10001"):
            missing = [k for k in ("dmst_stex_tp", "stk_cd", "ord_qty", "ord_uv", "trde_tp") if k not in body]
            if missing or body["trde_tp"] not in ("0", "3") or body["dmst_stex_tp"] != "KRX" \
                    or (body["trde_tp"] == "3") != (body["ord_uv"] == ""):
                return {"return_code": 2, "return_msg": f"입력 값 오류입니다[1511:bad order {missing or body}]"}, None, ""
            odno = f"{len(self.orders) + len(self.cancels) + 1:07d}"
            self.orders.append({"odno": odno, "code": body["stk_cd"], "buy": api_id == "kt10000",
                                "quantity": int(body["ord_qty"]), "limit": float(body["ord_uv"]) if body["trde_tp"] == "0" else None,
                                "status": "waiting", "date": body.get("_date", ""), "tr_id": api_id, "body": body})
            return {**ok, "ord_no": odno, "dmst_stex_tp": "KRX"}, None, ""
        if api_id == "kt10003":
            for o in self.orders:
                if o["odno"] == body.get("orig_ord_no") and o["status"] == "waiting":
                    o["status"] = "canceled"
                    no = f"{len(self.orders) + len(self.cancels) + 1:07d}"
                    self.cancels.append({"ord_no": no, "ori_ord": o["odno"], "code": o["code"], "quantity": o["quantity"],
                                         "date": o["date"]})
                    return {**ok, "ord_no": no, "base_orig_ord_no": o["odno"], "cncl_qty": z(o["quantity"], 10)}, None, ""
            return {"return_code": 2, "return_msg": "주문 실패[RC4027:취소할 수량이 없습니다]"}, None, ""
        return {"return_code": 2, "return_msg": f"[1504:없는 api-id {api_id}]"}, None, ""


def make_handler(kw: FakeKiwoom):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, obj, status=200, headers: dict | None = None):
            body = json.dumps(obj, ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json;charset=UTF-8")
            self.send_header("Content-Length", str(len(body)))
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _firewall(self) -> bool:
            if self.headers.get("User-Agent", "").startswith("Python-urllib"):
                page = b'<!DOCTYPE HTML PUBLIC "-//IETF//DTD HTML 2.0//EN">\r\n<html><head>\r\n<title>400 Bad Request</title>\r\n'
                self.send_response(400)
                self.send_header("Content-Type", "text/html")
                self.send_header("Content-Length", str(len(page)))
                self.end_headers()
                self.wfile.write(page)
                return True
            return False

        def do_GET(self):  # noqa: N802
            if self.path == "/fake/state":
                with kw.lock:
                    return self._send({"cash": kw.cash, "holdings": kw.holdings, "orders": kw.orders,
                                       "cancels": kw.cancels, "calls": kw.calls, "tokens": kw.tokens})
            self._send({"return_code": 2, "return_msg": "POST only"}, 405)

        def do_POST(self):  # noqa: N802
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            if self.path == "/fake/open":
                with kw.lock:
                    return self._send({"filled": kw.open_market(body["date"])})
            if self._firewall():
                return
            if self.path == "/oauth2/token":
                if body.get("grant_type") != "client_credentials" or not body.get("appkey") or not body.get("secretkey"):
                    return self._send({"return_code": 2, "return_msg": "입력 값 오류입니다[8020:입력파라미터로 appkey 또는 "
                                                                      "secretkey가 들어오지 않았습니다.]"})
                with kw.lock:
                    kw.tokens += 1
                    return self._send({"expires_dt": "20991231235959", "token_type": "bearer",
                                       "token": f"fake-token-{kw.tokens}", "return_code": 0, "return_msg": "정상적으로 처리되었습니다"})
            if not self.headers.get("authorization", "").startswith("Bearer fake-token-"):
                return self._send({"return_code": 3, "return_msg": "인증에 실패했습니다[8005:Token이 유효하지 않습니다]"})
            api_id = self.headers.get("api-id", "")
            paths = {"ka00001": "/api/dostk/acnt", "kt00001": "/api/dostk/acnt", "kt00018": "/api/dostk/acnt",
                     "kt00007": "/api/dostk/acnt", "ka10081": "/api/dostk/chart", "kt10000": "/api/dostk/ordr",
                     "kt10001": "/api/dostk/ordr", "kt10003": "/api/dostk/ordr"}
            if paths.get(api_id) != self.path:
                return self._send({"return_code": 2, "return_msg": f"[1504:{api_id} isn't served at {self.path}]"}, 404)
            with kw.lock:
                kw.calls.append({"path": self.path, "api_id": api_id, "body": body,
                                 "cont_yn": self.headers.get("cont-yn", ""), "next_key": self.headers.get("next-key", "")})
                answer, rows, field = kw.answer(api_id, body)
            if rows is None:
                return self._send(answer)
            start = int(self.headers.get("next-key") or 0) if self.headers.get("cont-yn") == "Y" else 0
            more = start + PAGE < len(rows)
            return self._send({**answer, field: rows[start:start + PAGE]},
                              headers={"cont-yn": "Y" if more else "N", "next-key": str(start + PAGE) if more else "",
                                       "api-id": api_id})

    return Handler


def serve(port: int = 0, cash: float = 100_000_000, data: Path | None = None) -> tuple[ThreadingHTTPServer, FakeKiwoom]:
    kw = FakeKiwoom(cash, data)
    server = Server(("127.0.0.1", port), make_handler(kw))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, kw


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=18081)
    ap.add_argument("--cash", type=float, default=100_000_000)
    ap.add_argument("--data", type=Path)
    a = ap.parse_args()
    server, _ = serve(a.port, a.cash, a.data)
    print(f"fake Kiwoom on http://127.0.0.1:{server.server_address[1]}", flush=True)
    threading.Event().wait()
