import React, { useEffect, useState } from 'react';
import { API_BASE_URL, fetchBackendHealth } from './api';

export default function App() {
  const [status, setStatus] = useState({
    loading: true,
    online: false,
    testsCount: 0,
    error: null,
  });

  useEffect(() => {
    let mounted = true;
    fetchBackendHealth().then((res) => {
      if (mounted) {
        setStatus({ loading: false, ...res });
      }
    });
    return () => {
      mounted = false;
    };
  }, []);

  return (
    <div className="portal-shell">
      <header className="portal-header">
        <div>
          <span className="badge">KARPAGAM COLLEGE OF ENGINEERING</span>
          <h1>KCE Question &amp; Assessment Portal</h1>
          <p>
            Full-Stack Local Environment — Frontend (<code>http://localhost:5173</code>) &amp;
            FastAPI Backend (<code>{API_BASE_URL}</code>)
          </p>
        </div>
        <div className={`status-pill ${status.online ? 'online' : 'offline'}`}>
          {status.loading
            ? 'Checking backend...'
            : status.online
            ? `Backend Online (${status.testsCount} tests)`
            : 'Backend Offline'}
        </div>
      </header>

      <main className="portal-grid">
        <div className="portal-card primary">
          <h2>🚀 Open KCE Assessment &amp; Question Paper Portal</h2>
          <p>
            Launch the full interactive portal for Syllabus Question Paper Generation (CIA 1, CIA 2,
            End Semester), Online MCQ &amp; Coding Test Creation, Live Code Execution, and Student
            Scores.
          </p>
          <div className="btn-row">
            <a href="/chat" className="btn btn-primary">
              Open Main Portal (/chat)
            </a>
            <a href="/login" className="btn btn-secondary">
              Faculty Login (/login)
            </a>
          </div>
        </div>

        <div className="portal-card">
          <h2>⚡ Quick Links &amp; API Docs</h2>
          <ul className="link-list">
            <li>
              <strong>Main Portal (Frontend Proxy):</strong>{' '}
              <a href="http://localhost:5173/chat">http://localhost:5173/chat</a>
            </li>
            <li>
              <strong>Direct FastAPI Backend:</strong>{' '}
              <a href={`${API_BASE_URL}/chat`} target="_blank" rel="noreferrer">
                {API_BASE_URL}/chat
              </a>
            </li>
            <li>
              <strong>Swagger API Documentation:</strong>{' '}
              <a href={`${API_BASE_URL}/docs`} target="_blank" rel="noreferrer">
                {API_BASE_URL}/docs
              </a>
            </li>
          </ul>
          <div className="credentials-box">
            <strong>Default Faculty Login:</strong>
            <div>Email: <code>karpagam@kce.ac.in</code></div>
            <div>Password: <code>karpagam</code></div>
          </div>
        </div>
      </main>
    </div>
  );
}
