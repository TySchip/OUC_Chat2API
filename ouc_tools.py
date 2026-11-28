"""Tool bridge adapted from yhcps/USTB_Chat2API (MIT), commit b626cdee.
Copyright (c) 2026 yhcps. See USTB_Chat2API-LICENSE.txt.
"""

import html
import json
import re
import uuid


class DSMLNormalizer:
    """Normalize the DeepSeek markers observed on OUC, including split SSE tags."""

    _pattern = re.compile(r'<(/?)(?:｜DSML｜|\|DSML\|)\s*'
                          r'(function_calls|tool_calls|tool_call|calls|invoke|parameter)(?=[\s>/])', re.I)
    _prefixes = ('<｜dsml｜', '</｜dsml｜', '<|dsml|', '</|dsml|')

    def __init__(self):
        self.pending = ""

    def feed(self, text):
        text = self.pending + text
        self.pending = ""
        position = text.rfind('<')
        tail = text[position:] if position >= 0 else ""
        lower = tail.lower()
        if tail and '>' not in tail and any(p.startswith(lower) or lower.startswith(p) for p in self._prefixes):
            self.pending, text = tail, text[:position]

        def replace(match):
            name = match.group(2).lower()
            name = 'tool_calls' if name in ('function_calls', 'calls') else name
            return '<' + match.group(1) + name

        return self._pattern.sub(replace, text)


TOOL_INSTRUCTION = """你可以通过输出特定格式的 XML 来调用工具。需要调用工具时，仅输出以下格式（不要附加其他文字、不要放进代码块），系统会执行工具并在下一轮把结果返回给你：
<tool_calls>
<invoke name="工具名">
<parameter name="参数名">参数值</parameter>
</invoke>
</tool_calls>
可在 <tool_calls> 内放多个 <invoke> 并行调用；不需要调用工具时正常用文字回答。
注意：工具调用 XML 只能出现在最终回复正文中，严禁写在思考/推理内容里——思考时用文字简述打算做什么即可。"""


def format_tools_prompt(tools: list) -> str:
    # Compact by design: the upstream school endpoint rejects large request bodies.
    # We keep name + a short description + top-level parameter names (and required
    # flags) only. Full JSON Schema is still enforced locally in validate_calls, so
    # the model only needs the call surface, not the whole schema.
    lines = ["# 可用工具"]
    for t in tools:
        if not isinstance(t, dict) or t.get("type") != "function":
            continue
        f = t.get("function") or {}
        name = f.get("name") or ""
        desc = " ".join((f.get("description") or "")[:200].split())
        params = f.get("parameters") or {}
        props = params.get("properties", {}) if isinstance(params, dict) else {}
        required = params.get("required", []) if isinstance(params, dict) else []
        if isinstance(props, dict) and props:
            names = list(props)[:12]
            param_names = ", ".join((k + ("(必填)" if k in required else "")) for k in names)
            lines.append(f"- {name}: {desc}；参数: {param_names}")
        else:
            lines.append(f"- {name}: {desc}")
    return "\n".join(lines) + "\n\n" + TOOL_INSTRUCTION


def render_tool_calls_xml(tool_calls: list) -> str:
    """历史 assistant 消息里的 tool_calls 还原为规范 XML（强化模型输出格式一致性）"""
    out = []
    for tc in tool_calls:
        fn = (tc or {}).get("function") or {} if isinstance(tc, dict) else {}
        args = fn.get("arguments", "{}")
        try:
            args_obj = json.loads(args) if isinstance(args, str) else (args or {})
        except json.JSONDecodeError:
            args_obj = {}
        if not isinstance(args_obj, dict):
            args_obj = {"value": args_obj}
        ps = "".join(f'<parameter name="{html.escape(k, quote=True)}">'
                     f'{html.escape(v if isinstance(v, str) else json.dumps(v, ensure_ascii=False), quote=False)}'
                     '</parameter>' for k, v in args_obj.items())
        out.append(f'<invoke name="{html.escape(fn.get("name", ""), quote=True)}">{ps}</invoke>')
    return "<tool_calls>" + "".join(out) + "</tool_calls>" if out else ""


_INVOKE_RE = re.compile(r'<invoke\b([^>]*)>(.*?)</invoke>', re.I | re.S)
_NAME_ATTR_RE = re.compile(r'name\s*=\s*["\']?([^"\'<>\s=]+)', re.I)
_PARAM_OPEN_RE = re.compile(r'<parameter\b([^>]*)>', re.I)
_FENCE_TAIL_RE = re.compile(r'(```xml|```)\s*$', re.I)
_FENCE_HEAD_RE = re.compile(r'^\s*(```xml|```)[ \t]*\n?', re.I)
# 流式开始/结束标签识别：容忍大小写与标签内空白（模型偶发 <tool_calls >、<TOOL_CALLS>）
_TC_OPEN_RE = re.compile(r'<tool_calls\s*>', re.I)
_TCC_OPEN_RE = re.compile(r'<tool_call\s*>', re.I)
_INVOKE_OPEN_RE = re.compile(r'<invoke\b', re.I)
_CLOSER_RES = {"tc": re.compile(r'</tool_calls\s*>', re.I),
               "single": re.compile(r'</tool_call\s*>', re.I),
               "inv": re.compile(r'</invoke\s*>', re.I)}
# 宽容闭合兜底：模型偶发把 </tool_calls> 笔误写成 </calls>/</call>/</tool_call> 等
# （实测泄露案例）。仅在精确闭合未命中时启用，且必须已有对应开块，误伤面极小。
_FUZZY_CLOSE_RE = re.compile(r'</(?:tool_?)?calls?\s*>', re.I)
_FUZZY_TAIL_RE = re.compile(r'</(?:tool_?)?calls?\s*>\s*$', re.I)  # 流末（flush）用
# 裸标签参数兜底：模型偶发不按 <parameter name=".."> 规范，改写 <file_path>值</file_path>
_RAW_PARAM_RE = re.compile(r'<(\w+)(?:\s[^>]*)?>([^<]*)</\1>', re.I)
_CLOSER_KEEP = 12  # 最长闭合标签 '</tool_calls>' 长度-1，流式扣住尾部防 closer 被分片拆开漏检


def _parse_params(body: str) -> dict:
    """从 invoke 内部解析参数（开标签整体捕获，避免属性越界）"""
    params, pos = {}, 0
    while True:
        om = _PARAM_OPEN_RE.search(body, pos)
        if not om:
            break
        nm = re.search(r'name\s*=\s*["\']?([^"\'<>\s=]+)', om.group(1))
        cm = re.search(r'</parameter>', body[om.end():], re.I)
        if not (nm and cm):
            break
        value = body[om.end():om.end() + cm.start()]
        params[nm.group(1).strip()] = (value[9:-3] if value.startswith('<![CDATA[')
                                      and value.endswith(']]>') else html.unescape(value))
        pos = om.end() + cm.end()
    return params


def parse_invokes_xml(xml: str) -> list:
    """从 XML 片段解析 [{name, arguments(JSON字符串)}]，兼容 invoke 标签携带额外属性"""
    calls = []
    for m in _INVOKE_RE.finditer(xml):
        nm = _NAME_ATTR_RE.search(m.group(1))
        calls.append({"name": (nm.group(1) if nm else "").strip(),
                      "arguments": json.dumps(_parse_params(m.group(2)), ensure_ascii=False)})
    return calls


_SELF_CLOSE_TMPL = r'<{name}\b([^<>]*?)/>'


def _selfclosing_search(text: str, known_tools: list):
    """在文本任意位置搜索自闭合工具标签 <tool a="1"/>，返回最早的 (match, call) 或 None"""
    best = None
    for t in known_tools:
        m = re.search(_SELF_CLOSE_TMPL.format(name=re.escape(t)), text, re.I)
        if m and (best is None or m.start() < best[0].start()):
            params = dict(re.findall(r'(\w+)\s*=\s*"([^"]*)"', m.group(1)))
            best = (m, {"name": t, "arguments": json.dumps(params, ensure_ascii=False)})
    return best


def extract_tool_calls(text: str, known_tools: list):
    """全文提取工具调用 XML -> (清理后的正文, OpenAI tool_calls 列表)
    支持: <tool_calls> 包裹 / <tool_call> 单数包裹 / 裸 <invoke> / 自闭合 <tool .../>，
    并清理紧贴调用块的 ```xml / ``` 围栏。"""
    spans = []  # (start, end, call)
    for pat in (r'<tool_calls>(.*?)</tool_calls>', r'<tool_call>(.*?)</tool_call>'):
        for m in re.finditer(pat, text, re.I | re.S):
            for c in parse_invokes_xml(m.group(1)):
                spans.append((m.start(), m.end(), c))
    for m in _INVOKE_RE.finditer(text):  # 裸 <invoke>（无包裹）
        if any(s <= m.start() < e for s, e, _ in spans):
            continue
        nm = _NAME_ATTR_RE.search(m.group(1))
        spans.append((m.start(), m.end(), {"name": (nm.group(1) if nm else "").strip(),
                                           "arguments": json.dumps(_parse_params(m.group(2)),
                                                                   ensure_ascii=False)}))
    for t in known_tools:  # 自闭合已知工具标签 <read path="..."/>（任意位置）
        for m in re.finditer(_SELF_CLOSE_TMPL.format(name=re.escape(t)), text, re.I):
            s, e = m.span()
            if not any(x <= s < y for x, y, _ in spans):
                params = dict(re.findall(r'(\w+)\s*=\s*"([^"]*)"', m.group(1)))
                spans.append((s, e, {"name": t,
                                     "arguments": json.dumps(params, ensure_ascii=False)}))
    if not spans:
        return text, []
    spans.sort(key=lambda x: x[0])
    clean, calls, last = [], [], 0
    for s, e, c in spans:
        if s < last:  # 与前一个 span 重叠（嵌套），跳过
            continue
        piece = _FENCE_TAIL_RE.sub('', text[last:s], count=1)  # 块前 ```xml 围栏
        clean.append(piece)
        last = e
        calls.append({"id": "call_" + uuid.uuid4().hex[:8], "type": "function",
                      "function": {"name": c["name"], "arguments": c["arguments"]}})
    tail = _FENCE_HEAD_RE.sub('', text[last:], count=1)  # 块后 ``` 围栏
    clean.append(tail)
    return "".join(clean).strip(), calls


class ReasoningXMLFilter:
    """思考内容(reasoning)流式过滤器：剥离其中的工具调用 XML。

    背景：模型偶尔违规把 <tool_calls>/<invoke> XML 写进思考区（TOOL_INSTRUCTION
    已禁止但无法 100% 保证），Trae 渲染思考内容时会把 <> 原文当回答直出——
    与 Ollama/Nemotron <think> 标签泄露同类问题。业界通用解法是代理层有状态
    流式过滤（thinkstrip、newt-agent#385 同思路）：跨分片追踪标签边界，块内
    内容整体丢弃。正文通道的工具调用桥不受影响——真正的调用由正文桥转换。"""

    # 注意：不能用 \b 收尾——分片在 '<tool_call'/'<tool_calls' 处断开时 \b 视为词边界，
    # 会把半截前缀误当完整开标签消费掉（'s>' 成孤儿、闭合永不匹配、后续思考被整段吞掉）。
    # 必须要求标签名后紧跟 >/空白// 才算开标签，其余情况交给 _hold 扣住等下一分片。
    OPEN_RE = re.compile(r'<(tool_calls|tool_call(?!s)|invoke)(?=[\s>/])', re.I)
    _OPEN_CAND = ("<tool_calls", "<tool_call", "<invoke")      # 跨分片拆开的开始标签前缀
    _CLOSE_CAND = ("</tool_calls", "</tool_call", "</invoke")  # 跨分片拆开的结束标签前缀

    def __init__(self):
        self.pending = ""     # 尾部疑似被拆分的标签前缀，扣住等下一分片
        self.suppress = False  # True=正在 XML 块内，丢弃内容
        self.tag = None       # 当前块类型: 'tool_calls' | 'invoke'（决定闭合标签）

    @staticmethod
    def _hold(buf: str, candidates) -> int:
        """buf 尾部若是某候选标签被拆开的前缀（如 '<tool_'），返回需扣住的长度"""
        # 上界不带 -1：分片恰好在 '<tool_calls' 与 '>' 之间断开时也要整体扣住，
        # 否则 '<' 起始的半截标签泄出，且对应的闭合标签随后也会跟泄露
        for k in range(min(len(buf), max(map(len, candidates))), 0, -1):
            tail = buf[-k:].lower()
            if any(p.startswith(tail) for p in candidates):
                return k
        return 0

    def feed(self, text: str) -> str:
        """输入 reasoning 增量 -> 应输出的 reasoning 增量"""
        if not text:
            return ""
        out, buf = [], self.pending + text
        while True:
            if self.suppress:
                # 只匹配与开块对应的闭合标签：外层 tool_calls 内的 </invoke>
                # 不能提前结束抑制（否则外层 </tool_calls> 会泄露为正文）
                m = re.search(rf'</{self.tag}\s*>', buf, re.I)
                if m:  # XML 块结束，恢复输出（块内内容已丢弃）
                    buf = buf[m.end():]
                    self.suppress = False
                    self.tag = None
                    continue
                hold = self._hold(buf, self._CLOSE_CAND)
                self.pending = buf[len(buf) - hold:] if hold else ""
                break
            m = self.OPEN_RE.search(buf)
            if m:  # 进入 XML 块
                out.append(buf[:m.start()])
                self.suppress = True
                self.tag = m.group(1).lower()
                buf = buf[m.end():]
                continue
            hold = self._hold(buf, self._OPEN_CAND)
            out.append(buf[:len(buf) - hold])
            self.pending = buf[len(buf) - hold:] if hold else ""
            break
        return "".join(out)

    def flush(self) -> str:
        """流结束：suppress 中说明 XML 未闭合（违规输出），整体丢弃；
        pending 恒为 '<' 开头的标签前缀碎片，未闭合即失效，一并丢弃（防半截标签泄露）"""
        self.pending = ""
        if self.suppress:
            self.suppress = False
            self.tag = None
        return ""


class ToolCallStreamParser:
    """流式增量检测工具调用 XML，避免把 <> 原文透传给客户端。
    支持 <tool_calls>/<tool_call> 包裹、裸 <invoke>、自闭合已知工具标签，
    并清理紧贴调用块的 ``` 围栏；未闭合块在 flush 按原文吐出（防截断丢失）。"""

    def __init__(self, known_tools=None):
        self.known = known_tools or []
        self.buf, self.mode, self.acc = "", None, ""
        self.count = 0
        self.found = False
        self.events = []           # 全部事件（用于日志）
        self._after_block = False  # 刚输出完一个调用块，下一段正文需剥离开头围栏

    def _hold(self, buf):
        """正文尾部疑似未完成的 '<tag...' 一律扣住，等下一个分片再判断"""
        i = buf.rfind("<")
        if i != -1 and 0 < len(buf) - i <= 64 and ">" not in buf[i:]:
            return len(buf) - i
        return 0

    def _match_selfclosing(self, text):
        return _selfclosing_search(text, self.known)

    def _evt(self, call):
        self.found = True
        ev = {"index": self.count, "id": "call_" + uuid.uuid4().hex[:8], "type": "function",
              "function": {"name": call["name"], "arguments": call["arguments"]}}
        self.count += 1
        self.events.append(ev)
        return ev

    def _emit_text(self, out_c, piece):
        """输出正文；若紧跟在调用块之后，剥离开头 ``` 围栏"""
        if not piece:
            return
        if self._after_block:
            piece = _FENCE_HEAD_RE.sub('', piece, count=1)
            self._after_block = False
        if piece:
            out_c.append(piece)

    def feed(self, text):
        """输入内容增量 -> (应输出的正文增量, [tool_calls事件])"""
        out_c, out_t = [], []
        self.buf += text
        while True:
            if self.mode is None:
                if not self.buf:
                    break
                if self._after_block:  # 块后紧邻的 ``` 围栏
                    stripped = _FENCE_HEAD_RE.sub('', self.buf, count=1)
                    self._after_block = False
                    if stripped != self.buf:
                        self.buf = stripped
                        continue
                sc = self._match_selfclosing(self.buf)
                sc_pos = sc[0].start() if sc else None
                m_tc = _TC_OPEN_RE.search(self.buf)
                m_tcc = _TCC_OPEN_RE.search(self.buf)
                m_inv = _INVOKE_OPEN_RE.search(self.buf)
                idx = [m.start() for m in (m_tc, m_tcc, m_inv) if m]
                if sc_pos is not None:
                    idx.append(sc_pos)
                if not idx:
                    hold = self._hold(self.buf)
                    if hold:
                        self._emit_text(out_c, self.buf[:-hold])
                        self.buf = self.buf[-hold:]
                    else:
                        self._emit_text(out_c, self.buf)
                        self.buf = ""
                    break
                cut = min(idx)
                if cut:
                    piece = _FENCE_TAIL_RE.sub('', self.buf[:cut], count=1)  # 块前 ```xml 围栏
                    if piece:
                        out_c.append(piece)
                    tail = self.buf[cut:]
                else:
                    tail = self.buf
                # cut 处分类：包裹开标签 / 裸 invoke / 自闭合（均容忍额外属性与空白）
                if m_tc and m_tc.start() == cut:
                    self.mode, self.acc = "tc", ""
                    tail = tail[m_tc.end() - cut:]
                elif m_tcc and m_tcc.start() == cut:
                    self.mode, self.acc = "single", ""
                    tail = tail[m_tcc.end() - cut:]
                elif m_inv and m_inv.start() == cut:
                    self.mode, self.acc = "inv", ""  # closer 到达后整体解析
                else:  # 自闭合已知工具标签
                    m, call = sc
                    out_t.append(self._evt(call))
                    self._after_block = True
                    tail = tail[m.end() - cut:]
                self.buf = tail
            else:
                cm = _CLOSER_RES[self.mode].search(self.buf)
                if not cm:
                    # closer 可能被分片拆在 acc/buf 边界（如 '...</tool_call' + 's>'）：
                    # 扣住尾部窗口（最长 closer 长度-1）并入下次匹配，其余先入 acc
                    keep = min(len(self.buf), _CLOSER_KEEP)
                    self.acc += self.buf[:len(self.buf) - keep]
                    self.buf = self.buf[len(self.buf) - keep:]
                    break
                self.acc += self.buf[:cm.start()]
                self.buf = self.buf[cm.end():]
                xml = self.acc if self.mode in ("tc", "single") else self.acc + "</invoke>"
                for c in parse_invokes_xml(xml):
                    out_t.append(self._evt(c))
                self.mode, self.acc = None, ""
                self._after_block = True
        return "".join(out_c), out_t

    def flush(self):
        """流结束: 残余完整自闭合调用转为事件；未闭合块按原文吐出（防丢失）
        返回 (残余正文, [tool_calls事件])"""
        left, evs = "", []
        if self.mode in ("tc", "single"):
            opener = "<tool_calls>" if self.mode == "tc" else "<tool_call>"
            left = opener + self.acc + self.buf
        elif self.mode == "inv":
            left = self.acc + self.buf
        else:
            left = self.buf
            sc = self._match_selfclosing(left)
            if sc:
                m, call = sc
                evs.append(self._evt(call))
                left = left[m.end():]
                if self._after_block:
                    left = _FENCE_HEAD_RE.sub('', left, count=1)
        self.buf = self.acc = ""
        self.mode = None
        return left, evs
