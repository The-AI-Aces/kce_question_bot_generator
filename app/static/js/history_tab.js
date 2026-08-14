// ============================================================
// HISTORY TAB
// ============================================================
let currentGenerateSessionId = null;
let currentSyllabusSessionId = null;
let currentHistoryCategory = 'test_gen';

function enterHistory() {
    showView('history');
    switchHistoryCategory('test_gen');
}

function switchHistoryCategory(category) {
    currentHistoryCategory = category;
    const btnTest = document.getElementById('history-tab-test');
    const btnSyl = document.getElementById('history-tab-syllabus');
    if (btnTest) btnTest.classList.toggle('active', category === 'test_gen');
    if (btnSyl) btnSyl.classList.toggle('active', category === 'syllabus');

    loadHistoryList(category);
}

async function loadHistoryList(category) {
    const listEl = document.getElementById('history-list');
    const detailEl = document.getElementById('history-detail');
    detailEl.style.display = 'none';
    listEl.style.display = 'block';
    listEl.className = 'scores-state';
    listEl.textContent = 'Loading history…';

    let data;
    try {
        const cat = category || currentHistoryCategory;
        const res = await fetch(`/api/chat-history?category=${cat}`);
        data = await res.json();
    } catch (e) {
        listEl.textContent = 'Could not load history: ' + e;
        return;
    }

    if (!data.sessions || data.sessions.length === 0) {
        const typeLabel = (category || currentHistoryCategory) === 'syllabus' ? 'Syllabus Question Paper' : 'Test Generation';
        listEl.textContent = `No previous ${typeLabel} chats yet.`;
        return;
    }

    listEl.className = '';
    listEl.innerHTML = '';
    data.sessions.forEach(s => {
        const card = document.createElement('div');
        card.className = 'test-card';
        card.style.cursor = 'pointer';
        const badgeText = s.category === 'syllabus' ? '📚 Syllabus Paper' : '🧪 Test Gen';
        const formattedDate = s.updated_at ? new Date(s.updated_at).toLocaleString() : '';
        card.innerHTML = `
            <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:4px;">
                <h4 style="margin:0;">${s.title || 'Untitled chat'}</h4>
                <span class="q-tag" style="font-size:11px;">${badgeText}</span>
            </div>
            <div class="attempt-row"><span>${formattedDate}</span></div>
        `;
        card.onclick = () => openHistorySession(s.id);
        listEl.appendChild(card);
    });
}

async function openHistorySession(sessionId) {
    const listEl = document.getElementById('history-list');
    const detailEl = document.getElementById('history-detail');

    const res = await fetch(`/api/chat-history/${sessionId}`);
    const session = await res.json();

    listEl.style.display = 'none';
    detailEl.style.display = 'block';
    detailEl.innerHTML = '';

    const backBtn = document.createElement('button');
    backBtn.className = 'back-btn';
    backBtn.textContent = '← All chats';
    backBtn.style.marginBottom = '14px';
    backBtn.onclick = () => { detailEl.style.display = 'none'; listEl.style.display = 'block'; };
    detailEl.appendChild(backBtn);

    const panel = document.createElement('div');
    panel.className = 'chat-panel';
    const window_ = document.createElement('div');
    window_.className = 'chat-window';
    window_.style.maxHeight = 'none';

    (session.messages || []).forEach(m => {
        addBubble(window_, m.text, m.sender);
    });

    panel.appendChild(window_);
    detailEl.appendChild(panel);
}

// ---- Persist the "Generate Test" chat transcript after each exchange ----
async function persistGenerateHistory() {
    const chatGenerate = document.getElementById('chat-generate');
    if (!chatGenerate) return;
    const bubbles = Array.from(chatGenerate.querySelectorAll('.bubble')).map(b => ({
        sender: b.classList.contains('user') ? 'user' : 'bot',
        text: b.innerHTML,
    }));
    if (bubbles.length === 0) return;

    if (!currentGenerateSessionId) {
        const firstUserMsg = bubbles.find(b => b.sender === 'user');
        const res = await fetch('/api/chat-history/new', {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ first_message: firstUserMsg ? firstUserMsg.text : 'New Test Gen Chat', category: 'test_gen' }),
        });
        const data = await res.json();
        currentGenerateSessionId = data.session_id;
    }

    await fetch(`/api/chat-history/${currentGenerateSessionId}/save`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ messages: bubbles, category: 'test_gen' }),
    });
}

// ---- Persist the "Syllabus Paper Generator" chat transcript ----
async function persistSyllabusHistory() {
    const chatSyllabus = document.getElementById('chat-syllabus');
    if (!chatSyllabus) return;
    const bubbles = Array.from(chatSyllabus.querySelectorAll('.bubble')).map(b => ({
        sender: b.classList.contains('user') ? 'user' : 'bot',
        text: b.innerHTML,
    }));
    if (bubbles.length === 0) return;

    if (!currentSyllabusSessionId) {
        const title = (syllabusState.course_code ? `${syllabusState.course_code} ${syllabusState.course_name || ''}` : 'Syllabus Paper Generator').trim();
        const res = await fetch('/api/chat-history/new', {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ first_message: title, category: 'syllabus' }),
        });
        const data = await res.json();
        currentSyllabusSessionId = data.session_id;
    }

    await fetch(`/api/chat-history/${currentSyllabusSessionId}/save`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ messages: bubbles, category: 'syllabus' }),
    });
}