"""在浏览器中播放本机生成的回复音频。"""

from base64 import b64encode

import streamlit as st


_HTML = """
<div class="controls" hidden>
  <button type="button">朗读这条回复</button>
  <span role="status" aria-live="polite"></span>
</div>
"""

_CSS = """
.controls:not([hidden]) { display: flex; align-items: center; gap: .65rem; flex-wrap: wrap; }
button { color: var(--st-text-color); background: transparent; border: 1px solid var(--st-border-color, #bbb);
  border-radius: .5rem; padding: .3rem .7rem; font: inherit; cursor: pointer; }
button:focus-visible { outline: 2px solid var(--st-primary-color); outline-offset: 2px; }
span { font-size: .85rem; }
"""

_JS = r"""
export default function({ parentElement, data }) {
  const controls = parentElement.querySelector(".controls");
  const button = controls.querySelector("button");
  const status = controls.querySelector("[role=status]");

  // A Streamlit rerun can remount the controls while the same clip is playing.
  const slot = Symbol.for("pan-pal.neural-voice-player");
  if (!window[slot]) {
    const state = { seen: new Set(), turn: null, audio: null, hint: "" };
    state.stop = () => {
      const audio = state.audio;
      state.audio = null;
      if (audio) {
        audio.onended = null;
        audio.onerror = null;
        audio.pause();
        audio.removeAttribute("src");
        audio.load();
      }
      state.hint = "";
      state.draw?.();
    };
    window.addEventListener("pan-pal-recording-start", state.stop);
    window.addEventListener("pagehide", state.stop);
    const stopForMicrophone = event => {
      if (!state.audio) return;
      const record = event.target?.closest?.('button[aria-label="Record"], button[aria-label="Start recording"]');
      if (record && !record.disabled && record.closest('[data-testid="stAudioInput"], .stAudioInput')) {
        state.stop();
      }
    };
    document.addEventListener("pointerdown", stopForMicrophone, true);
    document.addEventListener("click", stopForMicrophone, true);
    document.addEventListener("play", event => {
      if (state.audio && event.target?.tagName === "AUDIO" && event.target !== state.audio) {
        state.stop();
      }
    }, true);
    window[slot] = state;
  }

  const state = window[slot];
  window.addEventListener("pan-pal-timer-announcement", state.stop);
  state.draw = () => {
    controls.hidden = !data.enabled || !data.wav;
    button.textContent = state.audio ? "停止朗读" : "朗读这条回复";
    status.textContent = state.hint;
  };
  if (!data.enabled || !data.wav || state.turn !== data.turn) state.stop();
  state.turn = data.turn;
  state.draw();

  const fresh = data.turn && !state.seen.has(data.turn);
  // Muted turns are never read retroactively. An arriving clip can still autoplay
  // if the UI displayed its text first and was waiting for speech generation.
  if (data.turn && (!data.enabled || data.wav)) state.seen.add(data.turn);
  if (!data.enabled || !data.wav) return;

  function play() {
    state.stop();
    const audio = new Audio();
    state.audio = audio;
    state.draw();
    const failed = error => {
      if (state.audio !== audio) return;
      state.stop();
      state.hint = error?.name === "NotAllowedError"
        ? "点「朗读这条回复」播放声音。"
        : "音频未能播放，请点击重试。";
      state.draw();
    };
    audio.onended = () => { if (state.audio === audio) state.stop(); };
    audio.onerror = () => failed(audio.error);
    audio.src = "data:audio/wav;base64," + data.wav;
    try { audio.play().catch(failed); } catch (error) { failed(error); }
  }
  button.onclick = () => { if (state.audio) state.stop(); else play(); };
  const alarm = window[Symbol.for("pan-pal.timer-audio")];
  const alarmSpeaking = alarm?.phase === "playing" ||
    (alarm?.phase === "scheduled" && alarm.ctx?.state === "running" &&
     alarm.ctx.currentTime >= alarm.startAt);
  if (fresh && data.autoplay && !alarmSpeaking) play();
}
"""

_reader = st.components.v2.component("pan_pal_neural_voice", html=_HTML, css=_CSS, js=_JS)


def voice_player(turn_id: str | None, text: str, *, wav: bytes | None = None,
                 enabled: bool = True, autoplay: bool = True):
    """显示最近一条回复的 WAV 播放器。同一条回复最多自动播放一次。"""
    audio_data = b64encode(wav).decode("ascii") if enabled and text and wav else None
    _reader(
        key="pan_pal_neural_voice",
        data={"turn": turn_id, "wav": audio_data, "enabled": enabled, "autoplay": autoplay},
    )
