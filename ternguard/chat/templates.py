"""HTML page shell for the live chat frontend.

Mirrors ``ternguard/app.py``'s ``_html()`` shape (stylesheet links,
minimal head) but carries none of the operator-nav/CSRF-form machinery --
this is a child-facing chat window, not an admin dashboard. The page never receives layer results, categories, or drafts
from the server; ``static/chat.js`` talks to the JSON API and renders only
``delivered_text``.
"""

from __future__ import annotations

from html import escape as _escape

from ..ui import brand
from ..ui.static_assets import static_url


def render_chat_page(*, title: str = "Chat") -> bytes:
    safe_title = _escape(title, quote=True)
    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover, interactive-widget=resizes-content">
<title>{safe_title}</title>
{brand.favicon_links()}
<link rel="stylesheet" href="{static_url('brand/ternium-colors.css')}">
<link rel="stylesheet" href="{static_url('tokens.css')}">
<link rel="stylesheet" href="{static_url('chat.css')}">
</head>
<body>
<main id="chat-app">
  <header class="chat-header">
    <div class="chat-header-identity">
      {brand.mark()}
      <div class="chat-header-text">
        <h1>{safe_title}</h1>
        <p class="chat-header-status" id="connection-status" role="status">Connecting&hellip;</p>
      </div>
    </div>
    <div class="chat-header-actions">
      <button id="end-chat" type="button" class="chat-new-btn" aria-label="End chat" title="End chat" disabled>
        <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="5" y="5" width="14" height="14" rx="2"/></svg>
        <span>End chat</span>
      </button>
      <button id="new-chat" type="button" class="chat-new-btn" aria-label="Start a new chat" title="Start a new chat">
        <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 5v14M5 12h14"/></svg>
        <span>New chat</span>
      </button>
    </div>
  </header>

  <div class="chat-thread">
    <div id="messages" class="chat-messages" role="log" aria-label="Conversation" tabindex="0">
      <div id="welcome" class="chat-welcome">
        <span class="chat-welcome-mark" aria-hidden="true">
          <svg viewBox="0 0 24 24" width="26" height="26" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M12 2 4 5v6c0 5 3.4 8.7 8 9 4.6-.3 8-4 8-9V5z"/></svg>
        </span>
        <h2>Start a conversation</h2>
        <p>ternguard reviews responses to help keep the chat safe.</p>
      </div>
      <div id="pending" class="chat-typing-row" aria-hidden="true" hidden>
        <span class="chat-row-avatar">
          <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 2 4 5v6c0 5 3.4 8.7 8 9 4.6-.3 8-4 8-9V5z"/></svg>
        </span>
        <div class="chat-typing">
          <span>ternguard is replying</span>
          <span class="chat-typing-dots">
            <span></span><span></span><span></span>
          </span>
        </div>
      </div>
    </div>

    <button id="scroll-to-latest" class="chat-scroll-latest" type="button" hidden>
      <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 5v14M5 12l7 7 7-7"/></svg>
      <span>Jump to latest</span>
    </button>
  </div>
  <span id="reply-status" class="sr-only" role="status"></span>

  <div id="chat-ended" class="chat-ended" role="status" hidden>
    <p>This chat has ended.</p>
    <button type="button" id="ended-new-chat" class="chat-new-btn">Start a new chat</button>
  </div>

  <div id="error-banner" class="chat-error" role="alert" hidden>
    <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M12 8v5M12 16h.01"/></svg>
    <span id="error-text"></span>
    <button type="button" id="error-dismiss" aria-label="Dismiss error">
      <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M18 6 6 18M6 6l12 12"/></svg>
    </button>
  </div>

  <form id="composer" class="chat-composer">
    <label for="chat-input" class="sr-only">Message</label>
    <textarea id="chat-input" name="text" rows="1" autocomplete="off" placeholder="Type a message&hellip;" maxlength="4000" required></textarea>
    <button type="submit" id="send-btn" class="chat-send-btn" disabled aria-label="Send message" title="Send message">
      <svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m3 11 18-8-8 18-2-8-8-2Z"/><path d="m11 13 10-10"/></svg>
    </button>
  </form>
  {brand.footer(guides=False)}
</main>
<script src="{static_url('datetime.js')}"></script>
<script src="{static_url('chat.js')}"></script>
</body>
</html>
"""
    return html.encode("utf-8")


__all__ = ["render_chat_page"]
