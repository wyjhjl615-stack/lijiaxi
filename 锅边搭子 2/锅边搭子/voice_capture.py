"""录音结束即提交，同一段录音只交给转写程序一次。"""

import streamlit as st


def _finish_recording(number, key):
    if number != st.session_state.get("kitchen_mic_number", 0):
        return
    recording = st.session_state.get(key)
    if recording is not None:
        st.session_state["kitchen_mic_audio"] = recording.getvalue()
        st.session_state["kitchen_mic_number"] = number + 1


def voice_capture(disabled=False) -> bytes | None:
    number = st.session_state.get("kitchen_mic_number", 0)
    key = f"kitchen_mic_{number}"
    st.audio_input(
        "说完点停止，自动发送", key=key, sample_rate=16000, disabled=disabled,
        help="每次最多 30 秒。", on_change=_finish_recording, args=(number, key),
    )
    # 每次上传后换一个空录音控件，下一次可以直接录；普通页面重跑没有新录音。
    recording = st.session_state.pop("kitchen_mic_audio", None)
    return None if disabled else recording
