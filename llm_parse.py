#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""解析 LLM 返回的 JSON，尽量把每一条译文都救回来。

模型（尤其在高并发 / 不同采样下）会以多种形态返回同一批结果：
  1. 扁平字典        {"<id>": "译文", ...}                 ← 期望形态
  2. 对象数组        [{"id": "...", "en": "译文"}, ...]      ← 常见退化
  3. 对象数组(多字段) [{"id":"...","zh":"译文","en":"..."}]
  4. 上述几种混排、或夹带说明文字 / ```json 包裹
  5. 单个对象里嵌套 {"result": {...}} 或 {"translations": [...]}

旧实现只认第 1 种，数组退化时键变成 "id"/"en"，整批 0 命中。
这里用 raw_decode 逐个提取值，再按结构归一化成 {id: 译文}。
"""
from __future__ import annotations

import json

# 译文可能落到的字段名（按优先级）
_TRANS_KEYS = ("zh", "translation", "translated", "text", "value",
               "cn", "zh_CN", "zh-CN", "target", "output")
_SRC_KEYS = ("en", "source", "src", "original", "input")
_ID_KEYS = ("id", "key", "k", "i")


def _pick_translation(d: dict) -> str | None:
    for k in _TRANS_KEYS:
        v = d.get(k)
        if isinstance(v, str) and v.strip():
            return v
    for k in _SRC_KEYS:
        v = d.get(k)
        if isinstance(v, str) and v.strip():
            return v
    return None


def _looks_like_item(d: dict) -> str | None:
    """若是 {id, <译文>} 形态，返回它的 id；否则 None。"""
    if not d:
        return None
    for ik in _ID_KEYS:
        if ik in d and isinstance(d[ik], str):
            # 必须同时带一个译文/原文类字段，才当成 item（避免误伤普通扁平字典）
            if any(k in d for k in _TRANS_KEYS) or any(k in d for k in _SRC_KEYS):
                return d[ik]
            # 只有 {id:..} 两键以内，且值全是短字符串，也当作 item
            if len(d) <= 2 and all(isinstance(v, str) for v in d.values()):
                return d[ik]
    # 有些模型用 {"<id>": {"zh": "..."}} 形态
    return None


def _merge(out: dict, obj) -> None:
    """把任意 JSON 值归一化合并进 out。"""
    if isinstance(obj, dict):
        # 1) 先判断是不是单条 item 形态
        iid = _looks_like_item(obj)
        if iid is not None:
            tr = _pick_translation(obj)
            if isinstance(tr, str) and tr.strip():
                out[str(iid)] = tr
                return
        # 2) 命名容器：{"result"/"translations"/"data": {...}|[...]}
        handled_container = False
        for ck in ("result", "results", "translations", "data", "items", "output"):
            v = obj.get(ck)
            if isinstance(v, (dict, list)):
                _merge(out, v)
                handled_container = True
        if handled_container and not any(isinstance(v, str) for v in obj.values()):
            return
        # 3) 扁平字典（key 就是 id，value 是字符串译文）或 <id>:{...} 嵌套
        any_str = False
        for k, v in obj.items():
            if isinstance(v, str):
                # 排除 item 型字典里的字段名，避免把 "id"/"en" 写进结果
                if k in _ID_KEYS or k in _SRC_KEYS or k in _TRANS_KEYS:
                    continue
                out[str(k)] = v
                any_str = True
            elif isinstance(v, (dict, list)):
                # <id>: {zh/translation: ...}
                if isinstance(v, dict):
                    tr = _pick_translation(v)
                    if tr:
                        out[str(k)] = tr
                        any_str = True
                        continue
                sub = {}
                _merge(sub, v)
                if sub:
                    out.update(sub)
                any_str = True
        return
    if isinstance(obj, list):
        for item in obj:
            _merge(out, item)


def parse_objects(text: str) -> dict:
    """从任意文本里提取所有 JSON 对象/数组，归一化成 {id: 译文}。"""
    if not text:
        return {}
    # 常见包裹清理
    t = text.strip()
    if t.startswith("```"):
        t = t.strip("`")
        if t.lower().startswith("json"):
            t = t[4:]
    dec = json.JSONDecoder()
    out: dict = {}
    i, n = 0, len(t)
    while i < n:
        # 找下一个 { 或 [
        candidates = [x for x in (t.find("{", i), t.find("[", i)) if x >= 0]
        if not candidates:
            break
        start = min(candidates)
        try:
            obj, end = dec.raw_decode(t, start)
        except json.JSONDecodeError:
            i = start + 1
            continue
        _merge(out, obj)
        i = end
    # 去掉空的 / 非字符串
    return {k: v for k, v in out.items() if isinstance(v, str) and v.strip()}
