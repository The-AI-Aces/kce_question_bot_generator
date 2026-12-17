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

    // RENDER GENERATED QUESTION PAPER OR TEST QUESTIONS IF AVAILABLE
    if (session.paper) {
        const paperSection = document.createElement('div');
        paperSection.style.marginTop = '24px';
        paperSection.style.background = '#ffffff';
        paperSection.style.border = '1px solid var(--border)';
        paperSection.style.borderRadius = '12px';
        paperSection.style.padding = '20px';

        const p = session.paper;
        const examName = p.exam_type || 'EXAM';
        const cCode = p.course_code || '';
        const cName = p.course_name || '';
        paperSection.innerHTML = `
            <div style="border-bottom: 2px solid #0f172a; padding-bottom: 12px; margin-bottom: 16px;">
                <h3 style="margin: 0; color: #0f172a;">📄 Generated Question Paper: ${cCode} ${cName}</h3>
                <span class="q-tag" style="background:#e0e7ff; color:#3730a3; font-weight:700; margin-top:6px; display:inline-block;">${examName}</span>
            </div>
        `;

        if (p.part_a && p.part_a.length > 0) {
            let partAHtml = `<h4 style="margin:16px 0 10px; color:#1e293b; border-bottom:1px solid #e2e8f0; padding-bottom:4px;">PART A (2 Marks Each)</h4><ol style="padding-left:20px; line-height:1.6;">`;
            p.part_a.forEach(q => {
                partAHtml += `<li style="margin-bottom:8px;"><strong>${q.question || q.text || ''}</strong> <span style="font-size:11.5px; color:#64748b;">[${q.bloom || 'K2'}, CO${q.co || '1'}]</span></li>`;
            });
            partAHtml += `</ol>`;
            paperSection.innerHTML += partAHtml;
        }

        if (p.part_b && p.part_b.length > 0) {
            let partBHtml = `<h4 style="margin:20px 0 10px; color:#1e293b; border-bottom:1px solid #e2e8f0; padding-bottom:4px;">PART B (16 Marks Each)</h4><div style="display:flex; flex-direction:column; gap:14px;">`;
            p.part_b.forEach((item, idx) => {
                partBHtml += `<div style="background:#f8fafc; border:1px solid #e2e8f0; border-radius:8px; padding:12px;">`;
                partBHtml += `<div style="font-weight:700; margin-bottom:6px; color:#334155;">Question ${item.q_num || (11 + idx)}</div>`;
                if (item.subdivisions_a) {
                    item.subdivisions_a.forEach(sub => {
                        partBHtml += `<div style="margin-left:12px; margin-bottom:4px;">(a) ${sub.question} <span style="font-size:11.5px; color:#64748b;">[${sub.marks || 8} Marks, ${sub.bloom || 'K3'}, CO${sub.co || '1'}]</span></div>`;
                    });
                } else if (item.q_a) {
                    partBHtml += `<div style="margin-left:12px; margin-bottom:4px;">(a) ${item.q_a.question || item.q_a}</div>`;
                }
                partBHtml += `<div style="text-align:center; font-weight:700; color:#94a3b8; margin:6px 0;">(OR)</div>`;
                if (item.subdivisions_b) {
                    item.subdivisions_b.forEach(sub => {
                        partBHtml += `<div style="margin-left:12px; margin-bottom:4px;">(b) ${sub.question} <span style="font-size:11.5px; color:#64748b;">[${sub.marks || 8} Marks, ${sub.bloom || 'K3'}, CO${sub.co || '1'}]</span></div>`;
                    });
                } else if (item.q_b) {
                    partBHtml += `<div style="margin-left:12px; margin-bottom:4px;">(b) ${item.q_b.question || item.q_b}</div>`;
                }
                partBHtml += `</div>`;
            });
            partBHtml += `</div>`;
            paperSection.innerHTML += partBHtml;
        }

        detailEl.appendChild(paperSection);
    } else if (session.questions && session.questions.length > 0) {
        const qSection = document.createElement('div');
        qSection.style.marginTop = '24px';
        qSection.style.background = '#ffffff';
        qSection.style.border = '1px solid var(--border)';
        qSection.style.borderRadius = '12px';
        qSection.style.padding = '20px';

        let qHtml = `
            <div style="border-bottom: 2px solid #0f172a; padding-bottom: 12px; margin-bottom: 16px;">
                <h3 style="margin: 0; color: #0f172a;">🧪 Generated Test Questions (${session.questions.length} Questions)</h3>
            </div>
            <div style="display:flex; flex-direction:column; gap:16px;">
        `;

        session.questions.forEach((q, idx) => {
            qHtml += `
                <div style="background:#f8fafc; border:1px solid #e2e8f0; border-radius:8px; padding:14px;">
                    <div style="font-weight:700; color:#1e293b; margin-bottom:8px;">Q${idx + 1}. ${q.question || q.problem_statement || ''}</div>
            `;
            if (q.options && q.options.length > 0) {
                qHtml += `<div style="display:flex; flex-direction:column; gap:6px; margin:8px 0 12px 14px;">`;
                q.options.forEach(opt => {
                    const isCor = (q.correct_answer && String(opt).trim().toUpperCase().startsWith(String(q.correct_answer).trim().toUpperCase()));
                    const optStyle = isCor ? "color:#15803d; font-weight:700; background:#dcfce7; padding:4px 8px; border-radius:6px; border:1px solid #86efac;" : "color:#334155; padding:4px 8px;";
                    qHtml += `<div style="${optStyle}">${opt} ${isCor ? '✓ (Correct Answer)' : ''}</div>`;
                });
                qHtml += `</div>`;
            }
            if (q.explanation) {
                qHtml += `<div style="font-size:12.5px; color:#475569; background:#ffffff; border:1px solid #e2e8f0; border-radius:6px; padding:8px 10px; margin-top:6px;"><strong>Explanation:</strong> ${q.explanation}</div>`;
            }
            if (q.starter_code) {
                qHtml += `<div style="font-size:12px; margin-top:8px;"><strong style="color:#475569;">Starter Code:</strong><pre style="background:#1e293b; color:#f8fafc; padding:10px; border-radius:6px; overflow-x:auto;">${typeof q.starter_code === 'object' ? (q.starter_code.python || JSON.stringify(q.starter_code, null, 2)) : q.starter_code}</pre></div>`;
            }
            qHtml += `</div>`;
        });

        qHtml += `</div>`;
        qSection.innerHTML = qHtml;
        detailEl.appendChild(qSection);
    }
}

// ---- Persist the "Generate Test" chat transcript after each exchange ----
async function persistGenerateHistory(testData) {
    const chatGenerate = document.getElementById('chat-generate');
    if (!chatGenerate) return;
    const bubbles = Array.from(chatGenerate.querySelectorAll('.bubble')).map(b => ({
        sender: b.classList.contains('user') ? 'user' : 'bot',
        text: b.innerHTML,
    }));
    if (bubbles.length === 0) return;

    const payload = {
        messages: bubbles,
        category: 'test_gen',
    };
    if (testData && testData.questions) {
        payload.questions = testData.questions;
        payload.test_id = testData.test_id;
    } else if (window.lastGeneratedTest) {
        payload.questions = window.lastGeneratedTest.questions;
        payload.test_id = window.lastGeneratedTest.test_id;
    }

    if (!currentGenerateSessionId) {
        const firstUserMsg = bubbles.find(b => b.sender === 'user');
        const res = await fetch('/api/chat-history/new', {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                first_message: firstUserMsg ? firstUserMsg.text : 'New Test Gen Chat',
                category: 'test_gen',
                messages: payload.messages,
                questions: payload.questions || null,
                test_id: payload.test_id || null,
            }),
        });
        const data = await res.json();
        currentGenerateSessionId = data.session_id;
        return;
    }

    await fetch(`/api/chat-history/${currentGenerateSessionId}/save`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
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

    const paperPayload = (typeof currentPaper !== 'undefined' && currentPaper) ? currentPaper : null;

    if (!currentSyllabusSessionId) {
        const title = (syllabusState.course_code ? `${syllabusState.course_code} ${syllabusState.course_name || ''}` : 'Syllabus Paper Generator').trim();
        const res = await fetch('/api/chat-history/new', {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                first_message: title,
                category: 'syllabus',
                messages: bubbles,
                paper: paperPayload,
            }),
        });
        const data = await res.json();
        currentSyllabusSessionId = data.session_id;
        return;
    }

    await fetch(`/api/chat-history/${currentSyllabusSessionId}/save`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
            messages: bubbles,
            category: 'syllabus',
            paper: paperPayload,
        }),
    });
}