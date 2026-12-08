"""锅边搭子：一个网页会话对应一锅菜。"""

import math
import time
from functools import partial
from pathlib import Path
from uuid import uuid4

import streamlit as st

from cards import save_recipe_card, search_cards
from cooking_agent import CookingError, recipe_metadata, reply
from kitchen_mcp import KitchenMCPError
from kitchen_settings import browse_card_folders, connection_controls, library_controls
from neural_voice import VoiceError, synthesize
from speech import SpeechError, transcribe
from timer_alarm import timer_alarm
from voice_capture import voice_capture
from voice_player import voice_player

VOICES = {3: "普通话女声", 58: "普通话男声"}
SAMPLES = Path(__file__).resolve().parent / "试听"
ALARM_CLIPS = Path(__file__).resolve().parent / "提示音"


def new_pot():
    return {
        "kitchen": {"pan": [], "steps": [], "timer": None},
        "messages": [],
        "pending": None,
        "voice_draft": None,
    }


def recipe_source(message):
    recipe = message.get("recipe")
    if recipe and recipe["source"] == "general":
        st.caption("AI 通用做法")
        return
    # 旧会话只保留原文证据，避免给升级前的回答事后推断来源。
    if "recipe" not in message:
        return
    cards = [card for card in message.get("evidence", []) if card["title"] != "当前做菜卡目录"]
    for personal, label in ((True, "来自我的做菜卡"), (False, "参考本地做菜卡")):
        titles = dict.fromkeys(card["title"] for card in cards if bool(card.get("saved_by_user")) == personal)
        if titles:
            st.caption(f"{label} · {'、'.join(titles)}")


def recipe_editor(message, folder):
    recipe = message["recipe"]
    message_id = message["voice_id"]
    saved = message.get("saved_cards", {}).get(str(folder))
    if saved:
        st.success(f"已保存到 {saved}")
        st.caption("下次搜索会自动更新索引。")
        return
    if not message.get("editing_card"):
        if not st.button("存为我的做菜卡", key=f"edit_card_{message_id}"):
            return
        message["editing_card"] = True
    with st.form(f"save_card_{message_id}"):
        title = st.text_input("菜名", value=recipe["title"], key=f"card_title_{message_id}")
        body = st.text_area("做法和笔记", value=recipe["body"], height=220, key=f"card_body_{message_id}")
        st.caption(f"保存到 · {folder}")
        save = st.form_submit_button("保存做菜卡", type="primary")
        cancel = st.form_submit_button("取消")
    if cancel:
        message.pop("editing_card", None)
        st.rerun()
    if save:
        try:
            path = save_recipe_card(folder, title, body, message_id, original_title=recipe["title"])
        except (ValueError, OSError) as error:
            st.error(str(error))
        else:
            message.setdefault("saved_cards", {})[str(folder)] = str(path)
            message.pop("editing_card", None)
            st.rerun()


def show_message(message, folder):
    with st.chat_message(message["role"]):
        if message["role"] == "user":
            st.text(message["content"])
        else:
            recipe_source(message)
            st.write(message["content"])
            if message.get("recipe"):
                recipe_editor(message, folder)
        if message.get("actions") or message.get("evidence"):
            with st.expander("这一步用到的工具和做法卡"):
                if message.get("card_source"):
                    st.caption(f"本轮检索目录 · {message['card_source']}")
                    if not message.get("evidence"):
                        st.caption("这个文件夹里没有匹配的做菜卡。")
                for action in message.get("actions", []):
                    st.text(action)
                for card in message.get("evidence", []):
                    st.text(card["title"])
                    if "similarity" in card:
                        st.caption(f"向量余弦相似度 {card['similarity']:.3f}")
                    st.text(card["text"])


def read_reply(pot, speaker, enabled):
    last = pot["messages"][-1] if pot["messages"] else {}
    reply_id = last.get("voice_id")
    # 刚到的回复可以自动播放；更换声音时由用户决定是否重读上一条。
    requested = pot.pop("speak_next", None)
    playback_id = f"{reply_id}-{speaker}" if reply_id else None
    track = pot.get("voice_track") or {}
    if track.get("id") != playback_id:
        track = {}
    if enabled and reply_id and not pot["pending"] and not track.get("wav"):
        if track.get("error"):
            st.caption(track["error"])
        if requested == reply_id or st.button("用当前声音朗读这条回复"):
            with st.spinner("正在本机合成语音…"):
                try:
                    wav = synthesize(last["content"], speaker)
                except VoiceError as error:
                    track = {"id": playback_id, "error": str(error)}
                else:
                    track = {"id": playback_id, "wav": wav}
            pot["voice_track"] = track
            st.rerun()
    voice_player(playback_id, last.get("content", ""), wav=track.get("wav"),
                 enabled=enabled, autoplay=True)


@st.fragment(run_every=1)
def ticking_timer():
    timer = st.session_state.pot["kitchen"]["timer"]
    if not timer:
        return
    remaining = math.ceil(timer["ends_at"] - time.time())
    if remaining <= 0:
        # 切回静态的到点提醒，停止每秒刷新。
        st.rerun()
    hours, leftover = divmod(remaining, 3600)
    minutes, seconds = divmod(leftover, 60)
    clock = f"{hours}:{minutes:02d}:{seconds:02d}" if hours else f"{minutes:02d}:{seconds:02d}"
    st.metric(timer["label"], clock)


st.set_page_config(page_title="锅边搭子", page_icon="🍅", initial_sidebar_state="expanded")
if "pot" not in st.session_state:
    st.session_state.pot = new_pot()
pot = st.session_state.pot
kitchen = pot["kitchen"]

with st.sidebar:
    api_key = st.text_input("CloseAI API Key", type="password", autocomplete="off").strip()
    mcp_client = connection_controls()
    can_send = bool(api_key) or mcp_client.connected
    timer = kitchen["timer"]
    timer_section = st.container()
    alarm_section = st.container()
    if timer:
        with timer_section:
            st.subheader("厨房计时器")
            if timer["ends_at"] > time.time():
                ticking_timer()
                st.caption("请保持网页打开，到点会提醒你。")
                if st.button("取消倒计时", disabled=not mcp_client.connected,
                             help="通过已连接的本地厨房 MCP 取消计时。"):
                    try:
                        updated, _, _ = mcp_client.call("cancel_timer", {}, "取消倒计时", "", kitchen)
                    except KitchenMCPError as error:
                        st.error(str(error))
                    else:
                        pot["kitchen"] = updated
                        st.rerun()
            else:
                st.success(f"时间到了 · {timer['label']}")
                if st.button("收起提醒"):
                    kitchen["timer"] = None
                    st.rerun()
    card_folder, browse = library_controls()
    read_aloud = st.toggle("朗读回复", value=True)
    speaker = st.selectbox("回复的声音", list(VOICES), format_func=VOICES.get,
                           help="聊天朗读和计时提醒都使用这个声音。")
    if read_aloud:
        with st.expander("试听声音"):
            st.audio(str(SAMPLES / f"{VOICES[speaker]}.wav"), format="audio/wav")
    with alarm_section:
        deadline = timer["ends_at"] if timer else None
        clip = (ALARM_CLIPS / f"{VOICES[speaker]}.wav").read_bytes() if timer else None
        timer_alarm(str(deadline) if timer else None, deadline, clip)
    if kitchen["pan"] or kitchen["steps"]:
        st.subheader("这一锅")
        if kitchen["pan"]:
            st.caption("已记入锅的食材")
            st.text("、".join(kitchen["pan"]))
        if kitchen["steps"]:
            with st.expander("已完成的操作"):
                for number, step in enumerate(kitchen["steps"], 1):
                    st.text(f"{number}. {step}")
    if pot["messages"] or pot["pending"] or pot["voice_draft"]:
        if st.button("开始新的一锅", help="清空这次对话、锅内记录和计时器。"):
            st.session_state.pot = new_pot()
            st.rerun()

if browse:
    browse_card_folders()

st.title("锅边搭子")
with st.chat_message("assistant"):
    st.write("今天想吃什么？可以报菜名、告诉我手头有哪些食材，也可以问「我的菜谱库里有什么菜？」已经开火的话，告诉我做到哪一步了。")

for index, message in enumerate(pot["messages"]):
    # 老会话里已有结构化食谱，可直接从原回复恢复编辑入口，无须重新问模型。
    if (index and message["role"] == "assistant" and message.get("voice_id") and
            "recipe" not in message and pot["messages"][index - 1]["role"] == "user"):
        message["recipe"] = recipe_metadata(
            pot["messages"][index - 1]["content"], message["content"], message.get("evidence", []))
    show_message(message, card_folder)

read_reply(pot, speaker, read_aloud)

pending = pot["pending"]
if pending:
    show_message({"role": "user", "content": pending["text"]}, card_folder)
    if pending["error"]:
        st.error(pending["error"])
        retry, withdraw = st.columns(2)
        if retry.button("重试上一条", disabled=not can_send):
            pending["error"] = ""
            st.rerun()
        if withdraw.button("撤回这条消息"):
            pot["pending"] = None
            st.rerun()

if pot["voice_draft"] is not None:
    with st.form("voice_review"):
        draft = st.text_area("核对录音文字", value=pot["voice_draft"], max_chars=3500)
        send_voice = st.form_submit_button("发送这段话", disabled=not can_send)
        discard_voice = st.form_submit_button("放弃这段录音")
    if discard_voice:
        pot["voice_draft"] = None
        st.rerun()
    if send_voice:
        if draft.strip():
            pot["pending"] = {"text": draft.strip(), "error": ""}
            pot["voice_draft"] = None
            st.rerun()
        st.info("请先输入要发送的文字。")

busy = not can_send or bool(pending) or pot["voice_draft"] is not None
audio = voice_capture(disabled=busy)
placeholder = "在左侧连接厨房工具即可计时，填入 CloseAI API Key 即可聊做菜"
if api_key:
    placeholder = "锅里现在怎么样？打字后按回车发送"
elif mcp_client.connected:
    placeholder = "可以直接说「帮我计时两分钟」"
typed = st.chat_input(
    placeholder,
    key="kitchen_chat", max_chars=3500, disabled=busy,
)
if not busy and (typed or audio):
    text = (typed or "").strip()
    if audio and not text:
        try:
            with st.spinner("正在本机识别你说的话…"):
                text = transcribe(audio).strip()
        except SpeechError as error:
            st.error(str(error))
            st.stop()
    if len(text) > 3500:
        st.error("这段话有些长，请分成两次发送。")
    elif text:
        pot["pending"] = {"text": text, "error": ""}
        st.rerun()

if pending and not pending["error"]:
    user_message = {"role": "user", "content": pending["text"]}
    try:
        with st.spinner("正在看这一锅…"):
            answer, updated, evidence, actions = reply(
                api_key, pot["messages"] + [user_message], kitchen,
                partial(search_cards, directory=card_folder),
                kitchen_tools=mcp_client.call if mcp_client.connected else None,
            )
    except CookingError as error:
        pending["error"] = str(error)
    else:
        assistant_message = {
            "role": "assistant", "content": answer, "evidence": evidence, "actions": actions,
            "voice_id": uuid4().hex, "read_on_arrival": read_aloud,
            "recipe": recipe_metadata(user_message["content"], answer, evidence),
        }
        if evidence or any("查询做法卡" in action for action in actions):
            assistant_message["card_source"] = str(card_folder)
        st.session_state.pot = {
            **pot,
            "kitchen": updated,
            "messages": pot["messages"] + [user_message, assistant_message],
            "pending": None,
            "speak_next": assistant_message["voice_id"] if read_aloud else None,
            "voice_track": None,
        }
    st.rerun()
