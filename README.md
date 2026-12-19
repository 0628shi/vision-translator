# 工业视觉 XML 翻译工具 v6.0

用于工业视觉设备 XML 配置文件的翻译工具：把 XML 中 `<source>` 标签内的英文文本翻译为指定语言，并写入同一节点下的 `<translation>` 标签。支持大模型 / 百度 / 模拟三种翻译引擎，并支持回译验证。

## 功能特性

- 图形界面（Tkinter）与命令行两种使用方式
- 三种翻译引擎：
  - **大模型**：兼容 OpenAI 接口（内置通义千问、DeepSeek、OpenAI 预设）
  - **百度翻译**：官方翻译 API
  - **模拟翻译**：离线演示，使用内置术语表
- 内置工业视觉术语表 Prompt（Exposure Time/曝光时间、Gain/增益、Calibration/标定 等）
- **回译验证**：正向翻译后再回译，对比原文判断准确性
- 自动跳过无需翻译的纯数字 / 符号 / 单字符文本
- 翻译结果预览表格、进度条、日志输出
- 单文件 exe，免安装（Windows x64）

## 仓库内容

| 文件 | 说明 |
| --- | --- |
| `视觉翻译4.py` | 主程序源码 |
| `视觉翻译工具.spec` | PyInstaller 打包配置 |
| `dist/视觉翻译工具.exe` | 打包好的单文件可执行程序（Windows x64，约 18.7 MB） |
| `README.md` | 本说明 |

## 使用方式

### 图形界面

双击 `dist/视觉翻译工具.exe`（或运行 `python 视觉翻译4.py`），在界面中：

1. 选择源 XML 文件
2. 选择输出文件路径
3. 选择目标语言
4. 点击「🚀 开始」
5. 需要验证翻译质量时，勾选「🔄 回译验证（不输出文件，仅校验）」

### 命令行

```text
视觉翻译工具.exe <输入.xml> <输出.xml> [目标语言]
```

示例：

```text
视觉翻译工具.exe input.xml output.xml zh
```

语言代码：`zh`（简体中文）、`zh-tw`（繁體中文）、`en`、`ja`、`ko`、`vi`、`es`、`pt`、`ru`、`th`。

> 注：exe 为无控制台窗口的 GUI 版本，命令行方式调用时结果照常写入文件，但终端无打印输出。

## 配置说明

在界面中点击「⚙️ 设置」配置翻译引擎：

- **大模型**：API Key、Base URL、模型名（内置通义千问、DeepSeek、OpenAI 预设）
- **百度翻译**：APP ID、Secret Key
- **模拟翻译**：无需网络

配置保存在 exe（或脚本）同目录的 `translator_config.json`。API Key 以 Base64 编码存储（**并非加密**），请勿将该文件提交到公开仓库——本仓库已用 `.gitignore` 排除它。

## 支持的目标语言

简体中文、繁體中文、English、日本語、한국어、Tiếng Việt、Español、Português、Русский、ภาษาไทย

## 从源码运行 / 重新打包

```bash
pip install requests lxml
python "视觉翻译4.py"
```

打包为单文件 exe（需先 `pip install pyinstaller`）：

```bash
pyinstaller 视觉翻译工具.spec
```

或直接使用命令行参数：

```bash
pyinstaller --noconfirm --clean --onefile --windowed --name 视觉翻译工具 "视觉翻译4.py"
```

## 环境要求

- Windows 10/11 x64（tkinter 图形界面）
- 源码运行需要 Python 3.8+（依赖：`requests`、`lxml`）；exe 版本免 Python 环境
- 打包环境参考：Python 3.14 + PyInstaller 6.22（exe 已内置依赖）
