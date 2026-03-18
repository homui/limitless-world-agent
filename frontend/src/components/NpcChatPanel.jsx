import { useState } from "react";

export default function NpcChatPanel({ profile, disabled, onSend }) {
  const [text, setText] = useState("");

  const submit = (event) => {
    event.preventDefault();
    const message = text.trim();
    if (!profile?.name || !message || disabled) return;
    onSend({ npc_name: profile.name, message });
    setText("");
  };

  return (
    <form className="npc-chat" onSubmit={submit}>
      <label className="form-row">
        <span>发送私聊</span>
        <textarea
          value={text}
          onChange={(event) => setText(event.target.value)}
          rows={5}
          placeholder={disabled ? "当前无法私聊这个 NPC" : "输入你想单独告诉对方的话，或直接发问。"}
          disabled={disabled}
        />
      </label>
      <button type="submit" disabled={disabled}>
        发送私聊
      </button>
    </form>
  );
}
