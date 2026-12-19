# -*- coding: utf-8 -*-
"""
工业视觉 XML 翻译工具 v6.0
功能：翻译 + 回译验证
引擎：大模型 / 百度 / 模拟
"""

import os
import sys
import re
import json
import time
import hashlib
import logging
import threading
import base64
from abc import ABC, abstractmethod
from pathlib import Path
import base64

import requests
from lxml import etree

# 日志
logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s",
                    handlers=[logging.StreamHandler(sys.stdout)])
logger = logging.getLogger(__name__)


# ========== 配置管理 ==========
def get_config_path():
    if getattr(sys, 'frozen', False):
        return Path(sys.executable).parent / "translator_config.json"
    return Path(__file__).parent / "translator_config.json"


def load_config():
    p = get_config_path()
    if p.exists():
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except:
            pass
    return {}


def save_config(config):
    try:
        get_config_path().write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")
        return True
    except Exception as e:
        logger.error(f"保存失败: {e}")
        return False


def encode_key(text):
    return base64.b64encode(text.encode("utf-8")).decode("ascii") if text else ""


def decode_key(encoded):
    if not encoded:
        return ""
    try:
        return base64.b64decode(encoded.encode("ascii")).decode("utf-8")
    except:
        return encoded


# ========== Prompt ==========
VISION_PROMPT = """你是工业视觉领域的专业翻译引擎。规则：
1. 只输出译文，不添加解释
2. 术语：Exposure Time/曝光时间, Gain/增益, Trigger Mode/触发模式, Calibration/标定, Threshold/阈值, Edge Detection/边缘检测, Blob Analysis/斑点分析, Pattern Matching/模板匹配, Focus/对焦, Aperture/光圈, Strobe/频闪, Resolution/分辨率, False Positive/误报, Defect Detection/缺陷检测, FOV/视场, Ring Light/环形光, Backlight/背光源
3. 长句完整翻译，不截断
4. 保持语气和标点"""


# ========== 翻译引擎 ==========
class BaseTranslator(ABC):
    @abstractmethod
    def translate(self, text, target_lang):
        pass


class MockTranslator(BaseTranslator):
    GLOSSARY = {
        "en-zh": {"Exposure Time": "曝光时间", "Gain": "增益", "Calibration": "标定", "Threshold": "阈值", "Focus": "对焦"},
        "zh-en": {"曝光时间": "Exposure Time", "增益": "Gain", "标定": "Calibration", "阈值": "Threshold", "对焦": "Focus"},
    }

    def translate(self, text, target_lang):
        if not text or not text.strip():
            return text
        key = "en-zh" if target_lang.lower() in ("zh", "zh-tw") else "zh-en"
        d = self.GLOSSARY.get(key, {})
        s = text.strip()
        if s in d:
            return d[s]
        for src, dst in d.items():
            if src.lower() in s.lower():
                return s.replace(src, dst)
        return f"[MOCK]{text}"


class LLMTranslator(BaseTranslator):
    LANG_NAMES = {
        "zh": "简体中文", "zh-tw": "繁體中文", "en": "English",
        "ja": "日本語", "ko": "한국어", "vi": "Tiếng Việt",
        "es": "Español", "pt": "Português", "ru": "Русский", "th": "ภาษาไทย",
    }

    def __init__(self, api_key, base_url, model, qps=2.0):
        if not api_key:
            raise ValueError("API Key 为空")
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.min_interval = 1.0 / qps
        self.last_time = 0.0
        self.api_key = api_key
        self.session = requests.Session()
        adapter = requests.adapters.HTTPAdapter(pool_connections=2, pool_maxsize=4, max_retries=0)
        self.session.mount("https://", adapter)
        self.session.headers.update({"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"})
        logger.info(f"[LLM] {model} @ {base_url}")

    def _throttle(self):
        elapsed = time.time() - self.last_time
        if elapsed < self.min_interval:
            time.sleep(self.min_interval - elapsed)
        self.last_time = time.time()

    def translate(self, text, target_lang):
        if not text or not text.strip():
            return text
        lang_name = self.LANG_NAMES.get(target_lang.lower(), target_lang)
        url = f"{self.base_url}/chat/completions"
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": VISION_PROMPT},
                {"role": "user", "content": f"完整翻译为【{lang_name}】：\n\n{text}"}
            ],
            "max_tokens": 2000, "temperature": 0.1, "stream": False,
        }
        for attempt in range(3):
            self._throttle()
            try:
                resp = self.session.post(url, json=payload, timeout=60)
                if resp.status_code == 429 and attempt < 2:
                    time.sleep((attempt + 1) * 5)
                    continue
                resp.raise_for_status()
                data = resp.json()
                choices = data.get("choices", [])
                if choices:
                    content = choices[0].get("message", {}).get("content", "").strip()
                    if content:
                        return content
                return f"[EMPTY]{text}"
            except requests.Timeout:
                if attempt < 2:
                    time.sleep(3)
                    continue
                return f"[TIMEOUT]{text}"
            except Exception as e:
                logger.error(f"[LLM] {e}")
                if attempt < 2:
                    time.sleep(2)
                    continue
                return f"[ERROR]{text}"
        return f"[MAX_RETRY]{text}"


class BaiduTranslator(BaseTranslator):
    LANG_MAP = {"zh": "zh", "zh-tw": "cht", "en": "en", "ja": "jp", "ko": "kor",
                "vi": "vie", "es": "spa", "pt": "pt", "ru": "ru", "th": "th"}
    API_URL = "https://fanyi-api.baidu.com/api/trans/vip/translate"

    def __init__(self, app_id, secret_key, qps=0.5):
        if not app_id or not secret_key:
            raise ValueError("百度密钥为空")
        self.app_id = app_id
        self.secret_key = secret_key
        self.min_interval = 1.0 / qps
        self.last_time = 0.0
        self.session = requests.Session()
        adapter = requests.adapters.HTTPAdapter(pool_connections=1, pool_maxsize=2, max_retries=0)
        self.session.mount("https://", adapter)

    def _throttle(self):
        elapsed = time.time() - self.last_time
        if elapsed < self.min_interval:
            time.sleep(self.min_interval - elapsed)
        self.last_time = time.time()

    def translate(self, text, target_lang):
        if not text or not text.strip():
            return text
        to_lang = self.LANG_MAP.get(target_lang.lower(), target_lang.lower())
        from_lang = "en" if target_lang.lower() in ("zh", "zh-tw") else "zh"
        for attempt in range(3):
            self._throttle()
            salt = str(hash(text))[:8]
            sign = hashlib.md5(f"{self.app_id}{text}{salt}{self.secret_key}".encode()).hexdigest()
            params = {"q": text, "from": from_lang, "to": to_lang,
                      "appid": self.app_id, "salt": salt, "sign": sign}
            try:
                resp = self.session.post(self.API_URL, params=params, timeout=10)
                resp.raise_for_status()
                data = resp.json()
                if "trans_result" in data:
                    return data["trans_result"][0]["dst"]
                err = str(data.get("error_code", "?"))
                if err == "54003" and attempt < 2:
                    time.sleep((attempt + 1) * 3)
                    continue
                return f"[BAIDU_ERR_{err}]{text}"
            except Exception:
                if attempt < 2:
                    time.sleep(2)
                    continue
                return f"[BAIDU_ERR]{text}"
        return f"[BAIDU_MAX]{text}"


def create_translator():
    config = load_config()
    engine = config.get("engine", "mock")
    if engine == "llm":
        key = decode_key(config.get("llm_api_key", ""))
        url = config.get("llm_base_url", "https://dashscope.aliyuncs.com/compatible-mode/v1")
        model = config.get("llm_model", "qwen-plus")
        if key:
            try:
                return LLMTranslator(key, url, model)
            except Exception as e:
                logger.warning(f"LLM失败: {e}")
    elif engine == "baidu":
        aid = decode_key(config.get("baidu_app_id", ""))
        sk = decode_key(config.get("baidu_secret_key", ""))
        if aid and sk:
            try:
                return BaiduTranslator(aid, sk)
            except Exception as e:
                logger.warning(f"百度失败: {e}")
    logger.warning("使用模拟翻译器")
    return MockTranslator()


# ========== 核心业务 ==========
class XmlTranslationService:
    SOURCE_TAG = "source"
    TARGET_TAG = "translation"

    def __init__(self, translator):
        self.translator = translator

    @staticmethod
    def should_skip(text):
        stripped = text.strip()
        if not stripped:
            return True
        if len(stripped) == 1:
            cp = ord(stripped)
            is_cjk = ((0x4E00 <= cp <= 0x9FFF) or (0x3400 <= cp <= 0x4DBF) or
                      (0x3040 <= cp <= 0x30FF) or (0xAC00 <= cp <= 0xD7AF) or
                      (0xFF01 <= cp <= 0xFF60))
            return not is_cjk
        if re.match(r'^[\d\s\W]+$', stripped) and not any(c.isalpha() for c in stripped):
            return True
        if stripped.isascii() and not any(c.isalpha() for c in stripped):
            return True
        return False

    def translate_file(self, input_path, output_path, target_lang, progress_cb=None):
        results = []
        if not os.path.exists(input_path):
            logger.error(f"文件不存在: {input_path}")
            return results
        try:
            parser = etree.XMLParser(remove_blank_text=False, strip_cdata=False)
            tree = etree.parse(input_path, parser)
            root = tree.getroot()
            nodes = root.xpath(f"//{self.SOURCE_TAG}")
            if not nodes:
                nodes = root.xpath(f"//*[local-name()='{self.SOURCE_TAG}']")
            total = len(nodes)
            logger.info(f"找到 {total} 个节点")

            for idx, node in enumerate(nodes, 1):
                src = (node.text or "").strip()
                if self.should_skip(src):
                    parent = node.getparent()
                    tn = parent.find(self.TARGET_TAG)
                    if tn is None:
                        tn = parent.find(f"*[local-name()='{self.TARGET_TAG}']")
                    if tn is not None:
                        tn.text = src
                    results.append({"idx": idx, "source": src, "translation": src, "skipped": True})
                    if progress_cb:
                        progress_cb(idx, total, src, src, True)
                    continue

                logger.info(f"[{idx}/{total}] 翻译中...")
                translated = self.translator.translate(src, target_lang)
                parent = node.getparent()
                tn = parent.find(self.TARGET_TAG)
                if tn is None:
                    tn = parent.find(f"*[local-name()='{self.TARGET_TAG}']")
                if tn is not None:
                    tn.text = translated
                results.append({"idx": idx, "source": src, "translation": translated, "skipped": False})
                if progress_cb:
                    progress_cb(idx, total, src, translated, False)

            tree.write(output_path, pretty_print=True, xml_declaration=True, encoding="UTF-8")
            logger.info(f"完成 → {output_path}")
            return results
        except Exception as e:
            logger.error(f"错误: {e}", exc_info=True)
            return results

    def backtranslate_verify(self, input_path, target_lang, progress_cb=None):
        results = []
        if not os.path.exists(input_path):
            logger.error(f"文件不存在: {input_path}")
            return results
        back_lang = "en" if target_lang.lower() in ("zh", "zh-tw") else "zh"
        try:
            parser = etree.XMLParser(remove_blank_text=False, strip_cdata=False)
            tree = etree.parse(input_path, parser)
            root = tree.getroot()
            nodes = root.xpath(f"//{self.SOURCE_TAG}")
            if not nodes:
                nodes = root.xpath(f"//*[local-name()='{self.SOURCE_TAG}']")
            total = len(nodes)
            logger.info(f"[回译] 找到 {total} 个节点")

            for idx, node in enumerate(nodes, 1):
                src = (node.text or "").strip()
                if self.should_skip(src):
                    results.append({"idx": idx, "original": src, "forward": src, "backtrans": src, "skipped": True})
                    if progress_cb:
                        progress_cb(idx, total, src, src, src, True)
                    continue

                logger.info(f"[回译 {idx}/{total}] 正向翻译...")
                forward = self.translator.translate(src, target_lang)
                logger.info(f"[回译 {idx}/{total}] 回译中...")
                back = self.translator.translate(forward, back_lang)
                results.append({"idx": idx, "original": src, "forward": forward, "backtrans": back, "skipped": False})
                if progress_cb:
                    progress_cb(idx, total, src, forward, back, False)

            logger.info(f"[回译] 完成 {len(results)} 条")
            return results
        except Exception as e:
            logger.error(f"回译错误: {e}", exc_info=True)
            return results


# ========== GUI ==========
def launch_gui():
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk

    class SettingsWindow:
        ENGINE_OPTIONS = {
            "大模型 (通义千问/DeepSeek/OpenAI)": "llm",
            "百度翻译": "baidu",
            "模拟翻译 (离线)": "mock",
        }
        ENGINE_REV = {v: k for k, v in ENGINE_OPTIONS.items()}
        PRESETS = {
            "通义千问 (Qwen-Plus)": {"url": "https://dashscope.aliyuncs.com/compatible-mode/v1", "model": "qwen-plus"},
            "通义千问 (Qwen-Turbo)": {"url": "https://dashscope.aliyuncs.com/compatible-mode/v1", "model": "qwen-turbo"},
            "DeepSeek": {"url": "https://api.deepseek.com/v1", "model": "deepseek-chat"},
            "OpenAI (GPT-4o-mini)": {"url": "https://api.openai.com/v1", "model": "gpt-4o-mini"},
            "自定义": {"url": "", "model": ""},
        }

        def __init__(self, parent, on_save=None):
            self.parent = parent
            self.on_save = on_save
            self.config = load_config()
            self.win = tk.Toplevel(parent)
            self.win.title("⚙️ 设置")
            self.win.geometry("560x480")
            self.win.resizable(False, False)
            self.win.grab_set()
            self._build()
            self._load()

        def _build(self):
            f = ttk.Frame(self.win, padding=15)
            f.pack(fill=tk.BOTH, expand=True)
            ttk.Label(f, text="引擎:", font=("", 10, "bold")).grid(row=0, column=0, sticky=tk.W, pady=5)
            self.engine_var = tk.StringVar()
            cb = ttk.Combobox(f, textvariable=self.engine_var, values=list(self.ENGINE_OPTIONS.keys()), state="readonly", width=45)
            cb.grid(row=0, column=1, pady=5)
            cb.bind("<<ComboboxSelected>>", self._on_engine_change)

            self.lf = ttk.LabelFrame(f, text="大模型配置", padding=10)
            self.lf.grid(row=1, column=0, columnspan=2, sticky=tk.EW, pady=5)
            ttk.Label(self.lf, text="预设:").grid(row=0, column=0, sticky=tk.W, pady=3)
            self.pv = tk.StringVar(value="通义千问 (Qwen-Plus)")
            pc = ttk.Combobox(self.lf, textvariable=self.pv, values=list(self.PRESETS.keys()), state="readonly", width=35)
            pc.grid(row=0, column=1, pady=3)
            pc.bind("<<ComboboxSelected>>", self._on_preset)
            ttk.Label(self.lf, text="API Key:").grid(row=1, column=0, sticky=tk.W, pady=3)
            self.kv = tk.StringVar()
            ttk.Entry(self.lf, textvariable=self.kv, width=38, show="*").grid(row=1, column=1, pady=3)
            ttk.Label(self.lf, text="Base URL:").grid(row=2, column=0, sticky=tk.W, pady=3)
            self.uv = tk.StringVar()
            ttk.Entry(self.lf, textvariable=self.uv, width=38).grid(row=2, column=1, pady=3)
            ttk.Label(self.lf, text="模型:").grid(row=3, column=0, sticky=tk.W, pady=3)
            self.mv = tk.StringVar()
            ttk.Entry(self.lf, textvariable=self.mv, width=38).grid(row=3, column=1, pady=3)

            self.bf = ttk.LabelFrame(f, text="百度翻译配置", padding=10)
            self.bf.grid(row=2, column=0, columnspan=2, sticky=tk.EW, pady=5)
            ttk.Label(self.bf, text="APP ID:").grid(row=0, column=0, sticky=tk.W, pady=3)
            self.av = tk.StringVar()
            ttk.Entry(self.bf, textvariable=self.av, width=38).grid(row=0, column=1, pady=3)
            ttk.Label(self.bf, text="Secret Key:").grid(row=1, column=0, sticky=tk.W, pady=3)
            self.sv = tk.StringVar()
            ttk.Entry(self.bf, textvariable=self.sv, width=38, show="*").grid(row=1, column=1, pady=3)

            bf = ttk.Frame(f)
            bf.grid(row=3, column=0, columnspan=2, pady=15)
            ttk.Button(bf, text="测试", command=self._test).pack(side=tk.LEFT, padx=10)
            ttk.Button(bf, text="保存", command=self._save).pack(side=tk.LEFT, padx=10)
            ttk.Button(bf, text="取消", command=self.win.destroy).pack(side=tk.LEFT, padx=10)
            self.st = tk.StringVar()
            ttk.Label(f, textvariable=self.st, foreground="gray").grid(row=4, column=0, columnspan=2, sticky=tk.W)

        def _load(self):
            e = self.config.get("engine", "mock")
            self.engine_var.set(self.ENGINE_REV.get(e, list(self.ENGINE_OPTIONS.keys())[2]))
            self._on_engine_change(None)
            self.kv.set(decode_key(self.config.get("llm_api_key", "")))
            self.uv.set(self.config.get("llm_base_url", ""))
            self.mv.set(self.config.get("llm_model", ""))
            self.av.set(decode_key(self.config.get("baidu_app_id", "")))
            self.sv.set(decode_key(self.config.get("baidu_secret_key", "")))
            for n, p in self.PRESETS.items():
                if p["url"] == self.uv.get() and p["model"] == self.mv.get():
                    self.pv.set(n)
                    break

        def _on_engine_change(self, e):
            eng = self.ENGINE_OPTIONS.get(self.engine_var.get(), "mock")
            if eng == "llm":
                self.lf.grid()
                self.bf.grid_remove()
            elif eng == "baidu":
                self.lf.grid_remove()
                self.bf.grid()
            else:
                self.lf.grid_remove()
                self.bf.grid_remove()

        def _on_preset(self, e):
            p = self.PRESETS.get(self.pv.get())
            if p:
                self.uv.set(p["url"])
                self.mv.set(p["model"])

        def _test(self):
            eng = self.ENGINE_OPTIONS.get(self.engine_var.get(), "mock")
            self.st.set("测试中...")
            self.win.update_idletasks()

            def do():
                try:
                    if eng == "llm":
                        k = self.kv.get().strip()
                        u = self.uv.get().strip()
                        m = self.mv.get().strip()
                        if not k or not u or not m:
                            self.win.after(0, lambda: self.st.set("❌ 请填写完整"))
                            return
                        t = LLMTranslator(k, u, m)
                        r = t.translate("Hello World", "zh")
                        self.win.after(0, lambda: self.st.set(f"✅ → {r}"))
                    elif eng == "baidu":
                        a = self.av.get().strip()
                        s = self.sv.get().strip()
                        if not a or not s:
                            self.win.after(0, lambda: self.st.set("❌ 请填写完整"))
                            return
                        t = BaiduTranslator(a, s)
                        r = t.translate("Hello World", "zh")
                        self.win.after(0, lambda: self.st.set(f"✅ → {r}"))
                    else:
                        self.win.after(0, lambda: self.st.set("✅ 模拟无需网络"))
                except Exception as ex:
                    self.win.after(0, lambda: self.st.set(f"❌ {str(ex)[:80]}"))

            threading.Thread(target=do, daemon=True).start()

        def _save(self):
            eng = self.ENGINE_OPTIONS.get(self.engine_var.get(), "mock")
            cfg = {"engine": eng}
            if eng == "llm":
                cfg["llm_api_key"] = encode_key(self.kv.get().strip())
                cfg["llm_base_url"] = self.uv.get().strip()
                cfg["llm_model"] = self.mv.get().strip()
            elif eng == "baidu":
                cfg["baidu_app_id"] = encode_key(self.av.get().strip())
                cfg["baidu_secret_key"] = encode_key(self.sv.get().strip())
            if save_config(cfg):
                self.st.set("✅ 已保存")
                if self.on_save:
                    self.on_save()
                messagebox.showinfo("成功", "已保存")
            else:
                messagebox.showerror("失败", "保存失败")

    class MainApp:
        LANG_MAP = {
            "简体中文": "zh", "繁體中文": "zh-tw", "English": "en",
            "日本語": "ja", "한국어": "ko", "Tiếng Việt": "vi",
            "Español": "es", "Português": "pt", "Русский": "ru", "ภาษาไทย": "th",
        }

        def __init__(self, root):
            self.root = root
            self.root.title("工业视觉 XML 翻译工具 v6.0")
            self.root.geometry("750x550")
            self.root.resizable(False, False)
            self.service = None
            self._refresh()
            self.inp = tk.StringVar()
            self.out = tk.StringVar()
            self.results = []
            self._build()
            self._update_status()

        def _refresh(self):
            self.service = XmlTranslationService(create_translator())

        def _update_status(self):
            n = type(self.service.translator).__name__
            d = {"LLMTranslator": "🤖 大模型", "BaiduTranslator": "🔵 百度", "MockTranslator": "⚪ 模拟"}
            self.eng_var.set(f"引擎: {d.get(n, n)}")

        def _build(self):
            mb = tk.Menu(self.root)
            sm = tk.Menu(mb, tearoff=0)
            sm.add_command(label="⚙️ 设置", command=self._open_settings)
            sm.add_separator()
            sm.add_command(label="📂 配置目录", command=lambda: os.startfile(str(get_config_path().parent)))
            sm.add_separator()
            sm.add_command(label="关于", command=lambda: messagebox.showinfo("关于", "工业视觉翻译工具 v6.0"))
            mb.add_cascade(label="菜单", menu=sm)
            self.root.config(menu=mb)

            f = ttk.Frame(self.root, padding=15)
            f.pack(fill=tk.BOTH, expand=True)

            self.eng_var = tk.StringVar()
            ttk.Label(f, textvariable=self.eng_var, font=("", 9), foreground="#666").grid(row=0, column=0, columnspan=4, sticky=tk.W, pady=(0, 10))

            ttk.Label(f, text="源文件:").grid(row=1, column=0, sticky=tk.W, pady=5)
            ttk.Entry(f, textvariable=self.inp, width=50).grid(row=1, column=1, columnspan=2, pady=5, sticky=tk.EW)
            ttk.Button(f, text="浏览", command=self._browse_in).grid(row=1, column=3, padx=5)

            ttk.Label(f, text="输出:").grid(row=2, column=0, sticky=tk.W, pady=5)
            ttk.Entry(f, textvariable=self.out, width=50).grid(row=2, column=1, columnspan=2, pady=5, sticky=tk.EW)
            ttk.Button(f, text="浏览", command=self._browse_out).grid(row=2, column=3, padx=5)

            ttk.Label(f, text="语言:").grid(row=3, column=0, sticky=tk.W, pady=5)
            self.lang_cb = ttk.Combobox(f, values=list(self.LANG_MAP.keys()), state="readonly", width=47)
            self.lang_cb.set("简体中文")
            self.lang_cb.grid(row=3, column=1, columnspan=2, pady=5, sticky=tk.EW)

            self.bt_var = tk.BooleanVar(value=False)
            ttk.Checkbutton(f, text="🔄 回译验证（不输出文件，仅校验）", variable=self.bt_var).grid(row=4, column=0, columnspan=4, sticky=tk.W, pady=5)

            bf = ttk.Frame(f)
            bf.grid(row=5, column=0, columnspan=4, pady=12)
            self.go_btn = ttk.Button(bf, text="🚀 开始", command=self._go)
            self.go_btn.pack(side=tk.LEFT, padx=8)
            ttk.Button(bf, text="⚙️ 设置", command=self._open_settings).pack(side=tk.LEFT, padx=8)

            self.pv = tk.DoubleVar()
            ttk.Progressbar(f, variable=self.pv, maximum=100).grid(row=6, column=0, columnspan=4, sticky=tk.EW, pady=5)

            ttk.Label(f, text="日志:").grid(row=7, column=0, sticky=tk.W, pady=(8, 0))
            lf = ttk.Frame(f)
            lf.grid(row=8, column=0, columnspan=4, sticky=tk.NSEW, pady=5)
            f.rowconfigure(8, weight=1)
            f.columnconfigure(1, weight=1)

            self.log = tk.Text(lf, height=8, width=78, font=("Consolas", 9), state="disabled", bg="#1e1e1e", fg="#d4d4d4")
            sb = ttk.Scrollbar(lf, orient=tk.VERTICAL, command=self.log.yview)
            self.log.configure(yscrollcommand=sb.set)
            sb.pack(side=tk.RIGHT, fill=tk.Y)
            self.log.pack(fill=tk.BOTH, expand=True)

        def _log(self, msg):
            self.log.configure(state="normal")
            self.log.insert(tk.END, msg + "\n")
            self.log.see(tk.END)
            self.log.configure(state="disabled")

        def _browse_in(self):
            p = filedialog.askopenfilename(filetypes=[("XML", "*.xml"), ("All", "*.*")])
            if p:
                self.inp.set(p)
                base, ext = os.path.splitext(p)
                self.out.set(f"{base}_translated{ext}")

        def _browse_out(self):
            p = filedialog.asksaveasfilename(defaultextension=".xml", filetypes=[("XML", "*.xml")])
            if p:
                self.out.set(p)

        def _open_settings(self):
            SettingsWindow(self.root, on_save=lambda: (self._refresh(), self._update_status(), self._log("✅ 配置已更新")))

        def _go(self):
            inp = self.inp.get().strip()
            out = self.out.get().strip()
            lang = self.LANG_MAP.get(self.lang_cb.get(), "zh")
            is_bt = self.bt_var.get()

            if not inp:
                messagebox.showwarning("提示", "请选择文件")
                return
            if not os.path.exists(inp):
                messagebox.showerror("错误", f"文件不存在: {inp}")
                return
            if not is_bt and not out:
                messagebox.showwarning("提示", "请选择输出文件或勾选回译")
                return

            self.go_btn.configure(state="disabled")
            self.pv.set(0)
            self.results = []
            self._log(f"▶ {'回译' if is_bt else '翻译'} → {self.lang_cb.get()}")
            self._log("─" * 55)

            if is_bt:
                def cb(idx, total, orig, fwd, back, skip):
                    pct = (idx / total * 100) if total > 0 else 0
                    self.results.append({"idx": idx, "original": orig, "forward": fwd, "backtrans": back, "skipped": skip})
                    def upd():
                        self.pv.set(pct)
                        if orig.strip():
                            ic = "⏭" if skip else "🔄"
                            self._log(f"  [{idx}/{total}] {ic} {orig[:30]} → {back[:30]}")
                    self.root.after(0, upd)

                def worker():
                    try:
                        r = self.service.backtranslate_verify(inp, lang, progress_cb=cb)
                        self.root.after(0, lambda: self._done_bt(r))
                    except Exception as e:
                        logger.error(e)
                        self.root.after(0, lambda: self._done_bt([]))

                threading.Thread(target=worker, daemon=True).start()
            else:
                def cb(idx, total, src, dst, skip):
                    pct = (idx / total * 100) if total > 0 else 0
                    self.results.append({"idx": idx, "source": src, "translation": dst, "skipped": skip})
                    def upd():
                        self.pv.set(pct)
                        if src.strip():
                            ic = "⏭" if skip else "→"
                            self._log(f"  [{idx}/{total}] {ic} {src[:30]} → {dst[:30]}")
                    self.root.after(0, upd)

                def worker():
                    try:
                        r = self.service.translate_file(inp, out, lang, progress_cb=cb)
                        self.root.after(0, lambda: self._done(r, out))
                    except Exception as e:
                        logger.error(e)
                        self.root.after(0, lambda: self._done([], out))

                threading.Thread(target=worker, daemon=True).start()

        def _done(self, results, out_path):
            self.go_btn.configure(state="normal")
            if results:
                self.pv.set(100)
                self._log(f"✅ 完成 → {out_path}")
                self._show_result(results, out_path)
            else:
                self._log("❌ 失败")

        def _done_bt(self, results):
            self.go_btn.configure(state="normal")
            if results:
                self.pv.set(100)
                self._log(f"✅ 回译完成")
                self._show_bt_result(results)
            else:
                self._log("❌ 回译失败")

        def _show_result(self, results, out_path):
            w = tk.Toplevel(self.root)
            total = len(results)
            tr = sum(1 for r in results if not r.get("skipped"))
            sk = total - tr
            w.title(f"✅ 完成 - 翻译{tr} / 跳过{sk} / 共{total}")
            w.geometry("850x500")
            w.resizable(True, True)

            info = ttk.Frame(w, padding=10)
            info.pack(fill=tk.X)
            ttk.Label(info, text=f"📊 翻译:{tr} | 跳过:{sk} | 总计:{total}", font=("", 10, "bold")).pack(side=tk.LEFT)
            ttk.Label(info, text=f"输出: {out_path}", foreground="#666").pack(side=tk.RIGHT)

            tf = ttk.Frame(w, padding=10)
            tf.pack(fill=tk.BOTH, expand=True)
            cols = ("idx", "src", "dst", "st")
            tv = ttk.Treeview(tf, columns=cols, show="headings", height=22)
            tv.heading("idx", text="#")
            tv.heading("src", text="原文")
            tv.heading("dst", text="译文")
            tv.heading("st", text="状态")
            tv.column("idx", width=40, minwidth=40, stretch=False, anchor="center")
            tv.column("src", width=320, minwidth=100)
            tv.column("dst", width=320, minwidth=100)
            tv.column("st", width=80, minwidth=60, stretch=False, anchor="center")
            sy = ttk.Scrollbar(tf, orient=tk.VERTICAL, command=tv.yview)
            tv.configure(yscrollcommand=sy.set)
            tv.grid(row=0, column=0, sticky=tk.NSEW)
            sy.grid(row=0, column=1, sticky=tk.NS)
            tf.rowconfigure(0, weight=1)
            tf.columnconfigure(0, weight=1)

            for r in results:
                skip = r.get("skipped", False)
                st = "⏭ 跳过" if skip else "✅ 已翻译"
                tag = "skipped" if skip else "ok"
                tv.insert("", tk.END, values=(r["idx"], r["source"][:120], r["translation"][:120], st), tags=(tag,))
            tv.tag_configure("skipped", foreground="#999")
            tv.tag_configure("ok", foreground="#000")

            bf = ttk.Frame(w, padding=10)
            bf.pack(fill=tk.X)
            ttk.Button(bf, text="关闭", command=w.destroy).pack(side=tk.RIGHT)

        def _show_bt_result(self, results):
            w = tk.Toplevel(self.root)
            total = len(results)
            vr = sum(1 for r in results if not r.get("skipped"))
            sk = total - vr
            w.title(f"🔄 回译 - 验证{vr} / 跳过{sk} / 共{total}")
            w.geometry("960x550")
            w.resizable(True, True)

            info = ttk.Frame(w, padding=10)
            info.pack(fill=tk.X)
            ttk.Label(info, text=f"🔄 回译验证 | 验证:{vr} | 跳过:{sk}", font=("", 10, "bold")).pack(side=tk.LEFT)
            ttk.Label(info, text="⚠️ 不输出文件，仅供校验", foreground="#cc0000").pack(side=tk.RIGHT)

            tf = ttk.Frame(w, padding=10)
            tf.pack(fill=tk.BOTH, expand=True)
            cols = ("idx", "orig", "fwd", "back", "st")
            tv = ttk.Treeview(tf, columns=cols, show="headings", height=22)
            tv.heading("idx", text="#")
            tv.heading("orig", text="① 原文")
            tv.heading("fwd", text="② 正向翻译")
            tv.heading("back", text="③ 回译")
            tv.heading("st", text="状态")
            tv.column("idx", width=35, minwidth=35, stretch=False, anchor="center")
            tv.column("orig", width=230, minwidth=80)
            tv.column("fwd", width=230, minwidth=80)
            tv.column("back", width=230, minwidth=80)
            tv.column("st", width=70, minwidth=50, stretch=False, anchor="center")
            sy = ttk.Scrollbar(tf, orient=tk.VERTICAL, command=tv.yview)
            sx = ttk.Scrollbar(tf, orient=tk.HORIZONTAL, command=tv.xview)
            tv.configure(yscrollcommand=sy.set, xscrollcommand=sx.set)
            tv.grid(row=0, column=0, sticky=tk.NSEW)
            sy.grid(row=0, column=1, sticky=tk.NS)
            sx.grid(row=1, column=0, sticky=tk.EW)
            tf.rowconfigure(0, weight=1)
            tf.columnconfigure(0, weight=1)

            for r in results:
                skip = r.get("skipped", False)
                st = "⏭ 跳过" if skip else "🔄 已验证"
                tag = "skipped" if skip else "ok"
                tv.insert("", tk.END, values=(r["idx"], r["original"][:100], r["forward"][:100], r["backtrans"][:100], st), tags=(tag,))
            tv.tag_configure("skipped", foreground="#999")
            tv.tag_configure("ok", foreground="#006600")

            bf = ttk.Frame(w, padding=10)
            bf.pack(fill=tk.X)
            ttk.Label(bf, text="💡 对比①和③判断准确性", foreground="#666").pack(side=tk.LEFT)
            ttk.Button(bf, text="关闭", command=w.destroy).pack(side=tk.RIGHT)

    root = tk.Tk()
    MainApp(root)
    root.mainloop()


# ========== 入口 ==========
if __name__ == "__main__":
    if len(sys.argv) >= 3:
        inp = sys.argv[1]
        out = sys.argv[2]
        lang = sys.argv[3] if len(sys.argv) > 3 else "zh"
        svc = XmlTranslationService(create_translator())
        r = svc.translate_file(inp, out, lang)
        sys.exit(0 if r else 1)
    else:
        print("=" * 60)
        print("  工业视觉 XML 翻译工具 v6.0")
        print("  命令行: python vision_translator.py <in.xml> <out.xml> [lang]")
        print("  无参数启动GUI")
        print("=" * 60)
        launch_gui()