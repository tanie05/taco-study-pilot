import { useEffect, useRef, useState } from "react";
import { sendChatMessage, subscribeToChatEvents } from "../services/api";

export default function ChatWindow({ workspaceId }) {
  const [messages, setMessages] = useState([]);
  const [input, setInput] = useState("");
  const [sending, setSending] = useState(false);

  const [status, setStatus] = useState("Thinking...");
  const unsubscribeRef = useRef(null);

  // Close any open stream if the window unmounts mid-answer.
  useEffect(() => () => unsubscribeRef.current?.(), []);

  function finish(text) {
    unsubscribeRef.current?.();
    unsubscribeRef.current = null;
    setMessages((prev) => [...prev, { role: "assistant", text }]);
    setSending(false);
  }

  async function handleSend() {
    const question = input.trim();
    if (!question || sending) return;

    setMessages((prev) => [...prev, { role: "user", text: question }]);
    setInput("");
    setSending(true);
    setStatus("Thinking...");

    try {
      const { message_id } = await sendChatMessage(workspaceId, question);
      unsubscribeRef.current = subscribeToChatEvents(message_id, {
        onEvent: ({ stage, message, error, answer }) => {
          if (stage === "ready") return finish(answer);
          if (stage === "failed") return finish(error || "Something went wrong.");
          if (message) setStatus(message);
        },
        // EventSource auto-reconnects; the server replays current state.
        onError: () => setStatus("Having trouble connecting, retrying..."),
      });
    } catch (err) {
      finish(err.response?.data?.error || "Something went wrong.");
    }
  }

  return (
    <div className="chat-window">
      <div className="chat-messages">
        {messages.map((m, i) => (
          <div key={i} className={`chat-message chat-message-${m.role}`}>
            {m.text}
          </div>
        ))}
        {sending && <div className="chat-message chat-message-assistant">{status}</div>}
      </div>
      <div className="chat-input">
        <input
          value={input}
          placeholder="Ask a question about your documents..."
          onChange={(e) => setInput(e.target.value)}
          onKeyDown={(e) => e.key === "Enter" && handleSend()}
        />
        <button onClick={handleSend} disabled={sending}>
          Send
        </button>
      </div>
    </div>
  );
}
