"""侧栏中的厨房工具连接和本次会话使用的菜谱库。"""

from hashlib import sha256
from pathlib import Path
import sys

import streamlit as st

from cards import CARDS_DIR, build_card_index, card_index_status, inspect_card_folder, search_cards
from kitchen_mcp import KitchenMCP, KitchenMCPError


TOOL_LABELS = {
    "record_progress": "记录或纠正做菜进度",
    "start_timer": "启动或修改计时",
    "cancel_timer": "取消计时",
}


@st.cache_resource(scope="session", on_release=lambda client: client.close(), show_spinner=False)
def kitchen_client():
    return KitchenMCP()


def connect_current_server(client):
    # Rerun 会保留会话中的 MCP 子进程，而子进程只在启动时加载计时规则。
    try:
        revision = tuple(sha256(Path(__file__).with_name(name).read_bytes()).digest()
                         for name in ("kitchen_server.py", "cooking_agent.py"))
    except OSError:
        client.close()
        st.error("找不到或无法读取厨房工具程序，请检查项目文件后再连接。")
        return False
    if client.connected and st.session_state.get("kitchen_server_revision") == revision:
        return True
    if client.connected:
        client.close()
    try:
        with st.spinner("正在连接本机厨房工具…"):
            client.connect()
    except KitchenMCPError as error:
        st.error(str(error))
        return False
    st.session_state.kitchen_server_revision = revision
    return True


def connection_controls():
    client = kitchen_client()
    st.subheader("本地厨房 MCP")
    # 代码更新也可能清掉资源缓存，在网页会话里另存用户的连接选择。
    reconnect = client.connected or st.session_state.get("kitchen_wants_connection", False)
    connected = reconnect and connect_current_server(client)
    st.session_state.kitchen_wants_connection = connected
    if connected:
        st.success("已连接厨房工具")
        st.caption(" · ".join(TOOL_LABELS[name] for name in client.tools))
        if st.button("断开厨房工具"):
            st.session_state.kitchen_wants_connection = False
            client.close()
            st.rerun()
    else:
        if st.button("连接本地厨房 MCP") and connect_current_server(client):
            st.session_state.kitchen_wants_connection = True
            st.rerun()
        st.caption("连接后可以记录进度、启动或取消计时。")
    with st.expander("查看本地启动配置"):
        st.caption("Python")
        st.text(sys.executable)
        st.caption("厨房 MCP 程序")
        st.text(str(Path(__file__).with_name("kitchen_server.py").resolve()))
    return client


def select_card_folder(value):
    if not str(value).strip():
        raise ValueError("请输入做菜卡文件夹的路径。")
    folder = Path(str(value).strip()).expanduser().resolve()
    count = inspect_card_folder(folder)
    st.session_state.card_library = (str(folder), count)
    st.session_state.pop("card_path_error", None)


def apply_typed_card_folder():
    try:
        select_card_folder(st.session_state.card_path_input)
    except (ValueError, OSError, RuntimeError) as error:
        st.session_state.card_path_error = str(error)


def close_browser():
    st.session_state.card_browser_open = False


def navigate(folder):
    st.session_state.card_browser_location = str(folder)


@st.dialog("选择做菜卡文件夹", on_dismiss=close_browser)
def browse_card_folders():
    folder = Path(st.session_state.card_browser_location)
    st.text(str(folder))
    st.button("上一级", disabled=folder == folder.parent, on_click=navigate, args=(folder.parent,))
    try:
        children = sorted((p for p in folder.iterdir() if not p.name.startswith(".") and p.is_dir()),
                          key=lambda p: p.name.casefold())
    except OSError:
        st.warning("无法读取此目录，可以返回上一级，或在左侧直接填写路径。")
        children = []
    selected = st.selectbox("文件夹", [folder, *children], key=f"browse_cards_{folder}",
                            format_func=lambda p: "当前文件夹" if p == folder else p.name)
    st.button("进入选中的文件夹", disabled=selected == folder, on_click=navigate, args=(selected,))
    if st.button("使用选中的文件夹", type="primary"):
        try:
            select_card_folder(selected)
        except (ValueError, OSError, RuntimeError) as error:
            st.error(str(error))
        else:
            close_browser()
            st.rerun()


def index_controls(folder):
    st.caption("BGE 中文向量按意思找做法，关键词帮助匹配具体菜名和食材。")
    status = st.empty()
    if st.button("构建或更新向量索引"):
        try:
            with st.spinner("正在本机为做菜卡建立向量索引…"):
                build_card_index(folder)
        except (ValueError, OSError) as error:
            st.error(str(error))
    with st.expander("试搜做菜卡（无需 Key）"):
        with st.form(f"preview_card_search_{folder}"):
            query = st.text_input("描述想吃的菜或遇到的问题", placeholder="例如，想吃一碗热乎的带汤的面",
                                  max_chars=1800, key=f"card_query_{folder}")
            submitted = st.form_submit_button("搜索做菜卡")
        if submitted and not query.strip():
            st.info("先写一句想搜的内容。")
        elif submitted:
            try:
                with st.spinner("正在本机检索…"):
                    cards = search_cards(query.strip(), folder)
            except (ValueError, OSError) as error:
                st.error(str(error))
            else:
                if not cards:
                    st.info("这个文件夹里没有找到相关做法。")
                for card in cards:
                    st.text(card["title"])
                    if "similarity" in card:
                        st.caption(f"语义相似度 {card['similarity']:.2f}")
                    st.text(card["text"])
    # 搜索也可能首次构建索引，所以在处理完此轮操作后再显示状态。
    try:
        count, chunks, ready = card_index_status(folder)
    except (ValueError, OSError) as error:
        status.warning(str(error))
    else:
        state = "索引已就绪" if ready else "索引待构建或更新"
        status.caption(f"{state} · {count} 张卡 · {chunks} 个片段")


def library_controls():
    st.subheader("本地 RAG 做菜卡")
    if "card_library" not in st.session_state:
        try:
            select_card_folder(CARDS_DIR)
        except (ValueError, OSError, RuntimeError):
            st.session_state.card_library = (str(CARDS_DIR), 0)
    active, _ = st.session_state.card_library
    st.caption(f"当前使用 · {Path(active).name}")
    if st.button("选择做菜卡文件夹…"):
        navigate(Path.home() if active == str(CARDS_DIR) else Path(active).parent)
        st.session_state.card_browser_open = True
    with st.expander("查看或输入文件夹路径"):
        st.text(active)
        with st.form("select_card_library"):
            st.text_input("做菜卡文件夹路径", placeholder="例如 ~/Documents/我的菜谱", key="card_path_input")
            st.form_submit_button("使用这个路径", on_click=apply_typed_card_folder)
        if st.session_state.get("card_path_error"):
            st.error(st.session_state.card_path_error)
        st.caption("读取所选文件夹中的 UTF-8 文本或 Markdown 做菜卡（.txt、.md）。")
    index_controls(Path(active))
    return Path(active), st.session_state.get("card_browser_open", False)
