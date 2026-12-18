"""
code_runner — darling_chat 插件的代码运行模块

功能:
  - 多轮交互：用户发送代码 → bot询问输入 → 用户回复 → 运行代码
  - 大模型意图识别：判断用户是想指定输入还是自动输入
  - 大模型自动生成输入：根据代码分析生成合适的测试数据
  - 安全沙箱运行：使用 PythonSandbox 运行代码
"""

import importlib
import re
import sys
import os
import time
from typing import Dict, Optional, List

from openai import OpenAI


def _load_zhi_sandbox(module_name: str):
    """延迟加载可选插件 ZhiZhangConee 的模块。

    该插件是第三方代码，不在本仓库内分发；只在真正需要执行代码时才导入，
    这样未安装它的环境仍能加载 darling_chat 的其它功能。
    """
    plugin_dir = os.path.dirname(os.path.abspath(__file__))
    plugins_parent = os.path.dirname(os.path.dirname(plugin_dir))
    if plugins_parent not in sys.path:
        sys.path.insert(0, plugins_parent)
    try:
        module = importlib.import_module(f"plugins.ZhiZhangConee.mods.{module_name}")
    except ImportError as exc:
        raise RuntimeError(
            "code_runner 需要可选插件 ZhiZhangConee (plugins/ZhiZhangConee)，请安装后再使用代码运行功能"
        ) from exc
    return module


class CodeRunner:
    """代码运行器：管理多轮交互、意图识别、自动输入生成和代码运行"""

    DEFAULT_MODEL = "ep-20260511202941-qr87l"
    SESSION_TIMEOUT = 300  # 会话超时5分钟

    def __init__(self, base_url: str, api_key: str, model: str = None):
        self.base_url = base_url
        self.api_key = api_key
        self.model = model or self.DEFAULT_MODEL
        self.client = OpenAI(base_url=base_url, api_key=api_key)
        self.sessions: Dict[str, dict] = {}  # user_id -> {"code": str, "time": float}
        self.idea = _load_zhi_sandbox("idea").Idea()

    # ================================================================
    # 会话管理
    # ================================================================

    def is_waiting_input(self, user_id: str) -> bool:
        """检查用户是否在等待输入状态（超时自动清除）"""
        if user_id in self.sessions:
            session = self.sessions[user_id]
            if time.time() - session.get('time', 0) > self.SESSION_TIMEOUT:
                self.sessions.pop(user_id, None)
                return False
            return True
        return False

    def start_session(self, user_id: str, code: str):
        """开始代码运行会话，保存代码并记录时间"""
        self.sessions[user_id] = {
            'code': code,
            'time': time.time()
        }

    def finish_session(self, user_id: str) -> Optional[str]:
        """结束会话，返回保存的代码"""
        session = self.sessions.pop(user_id, None)
        if session:
            return session['code']
        return None

    # ================================================================
    # 大模型意图识别
    # ================================================================

    def judge_intent(self, user_text: str) -> str:
        """用大模型判断用户意图：'auto'（自动输入）或 'manual'（指定输入）

        先做快速关键词匹配，匹配不到再调用大模型。
        """
        # 快速关键词匹配
        auto_keywords = [
            '自动', '随便', '你决定', '都行', '默认', '随机',
            '你看着办', '自己填', '你选', '随意', '你生成',
            '帮我填', '你帮我', '你来'
        ]
        if any(kw in user_text for kw in auto_keywords):
            return 'auto'

        # 调用大模型判断
        try:
            prompt = f"""你是一个代码运行助手。用户发送了一段代码后回复了一句话。
请判断用户的回复意图：
- "指定输入"：用户想自己指定代码的输入内容
- "自动输入"：用户想让你自动生成合适的输入数据

用户回复：{user_text}

请只回复 "指定输入" 或 "自动输入"，不要其他内容。"""

            response = self.client.chat.completions.create(
                model=self.model,
                messages=[{"role": "user", "content": prompt}],
                temperature=0.1,
                max_tokens=10
            )
            result = response.choices[0].message.content.strip()
            if '自动' in result:
                return 'auto'
            return 'manual'
        except Exception:
            # 大模型调用失败，默认按指定输入处理
            return 'manual'

    # ================================================================
    # 大模型自动生成输入
    # ================================================================

    def generate_inputs(self, code: str) -> List[str]:
        """用大模型分析代码，自动生成合适的测试输入数据

        分析代码中的 input() 调用，为每个调用生成合适的测试数据。
        大模型调用失败时用默认输入（1, 2, 3...）。
        """
        try:
            prompt = f"""你是一个Python代码测试专家。请分析以下代码，为每个 input() 调用生成最合适的测试输入。

代码：
{code}

分析要求：
1. 统计代码中 input() 调用的准确数量
2. 分析每个 input() 的上下文：是用于数学运算还是字符串处理？
3. 如果 input() 用于数学运算（如 int(input())、float(input())、a*b、2**a 等），必须生成纯数字
4. 如果 input() 用于字符串处理（如 print(input())、字符串拼接等），生成有意义的字符串
5. 输入数据必须能让代码正常运行，不能导致类型错误

输出格式：只返回输入数据，每行一个输入，不要解释，不要代码块标记，不要序号

输入数据："""

            response = self.client.chat.completions.create(
                model=self.model,
                messages=[{"role": "user", "content": prompt}],
                temperature=0.7,
                max_tokens=100
            )
            result = response.choices[0].message.content.strip()
            # 按行分割，过滤空行和可能的代码块标记
            inputs = []
            for line in result.split('\n'):
                line = line.strip()
                if line and not line.startswith('```'):
                    inputs.append(line)
            if inputs:
                return inputs
        except Exception:
            pass

        # 大模型调用失败，用默认输入
        input_count = code.count('input(')
        return [str(i + 1) for i in range(max(input_count, 1))]

    # ================================================================
    # 手动输入解析
    # ================================================================

    def parse_manual_inputs(self, user_text: str) -> List[str]:
        """解析用户手动指定的输入，按逗号/换行分割"""
        parts = re.split(r'[，,\n]', user_text)
        return [p.strip() for p in parts if p.strip()]

    # ================================================================
    # 代码运行
    # ================================================================

    def run_code(self, code: str, inputs: List[str]) -> str:
        """运行代码，返回结果字符串

        复用 Idea 类的编码修复和危险检测，使用 PythonSandbox 运行。
        注意：PythonSandbox 返回 (result, error)，出错时 result=None, error=错误信息
        """
        try:
            # 修复编码 + 危险检测
            code = self.idea.fix_code_encoding_efficient(code)

            python_sandbox = _load_zhi_sandbox("PythonSandbox").PythonSandbox
            sdx = python_sandbox(timeout=15, memory_limit=50)
            if inputs:
                result, error = sdx.execute_code_with_inputs(code, inputs)
            else:
                result, error = sdx.execute_code(code)

            # 优先返回错误信息（PythonSandbox 出错时 result=None, error=错误信息）
            if error:
                return f"运行出错:\n{error}"
            return str(result) if result else "（无输出）"
        except Exception as e:
            return f"运行出错: {e}"

    # ================================================================
    # 完整处理流程
    # ================================================================

    async def handle_user_reply(self, user_id: str, user_text: str) -> str:
        """处理用户在等待输入状态下的回复，返回运行结果

        流程：
        1. 取出保存的代码
        2. 意图识别（自动输入 / 指定输入）
        3. 生成或解析输入数据
        4. 运行代码
        5. 返回结果
        """
        code = self.finish_session(user_id)
        if not code:
            return "会话已超时，请重新发送代码喵~"

        # 意图识别
        intent = self.judge_intent(user_text)

        if intent == 'auto':
            # 大模型自动生成输入
            inputs = self.generate_inputs(code)
            input_desc = f"自动生成输入: {', '.join(inputs)}"
        else:
            # 用户手动指定输入
            inputs = self.parse_manual_inputs(user_text)
            input_desc = f"指定输入: {', '.join(inputs)}" if inputs else "无输入"

        # 运行代码
        result = self.run_code(code, inputs)

        return f"{input_desc}\n\n结果如下喵~\n{result}"
