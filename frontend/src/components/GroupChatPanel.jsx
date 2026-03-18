import { useState } from "react";

export default function GroupChatPanel({ disabled, onSend }) {
  const [text, setText] = useState("");

  const submit = (event) => {
    event.preventDefault();
    const value = text.trim();
    if (!value || disabled) return;
    onSend(value);
    setText("");
  };

  return (
    <form className="group-chat-form" onSubmit={submit}>
      <label className="form-row">
        <span>发送到公共频道</span>
        <textarea
          value={text}
          onChange={(event) => setText(event.target.value)}
          rows={4}
          placeholder="在公共频道试探、发问或表态。所有在线人物都可能看到。"
          disabled={disabled}
        />
      </label>
      <button type="submit" disabled={disabled}>
        发送群聊
      </button>
    </form>
  );
}
