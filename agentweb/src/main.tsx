import React from 'react'
import ReactDOM from 'react-dom/client'
import { BrowserRouter, Routes, Route, Navigate } from 'react-router-dom'
import './styles/global.css'
import LoginPage from './pages/LoginPage'
import ChatPage from './pages/ChatPage'
import FilesPage from './pages/FilesPage'
import AdminPage from './pages/AdminPage'
import AiOpsWorkbenchPage from './pages/AiOpsWorkbenchPage'
import { useChatStore } from './store'

// Apply theme before first paint to avoid flash-of-wrong-theme.
document.documentElement.dataset.theme = useChatStore.getState().theme || 'light'

function PrivateRoute({ children }: { children: React.ReactNode }) {
  const username = useChatStore((s) => s.auth.username)
  return username ? <>{children}</> : <Navigate to="/login" replace />
}

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <BrowserRouter>
      <Routes>
        <Route path="/login" element={<LoginPage />} />
        <Route
          path="/chat"
          element={
            <PrivateRoute>
              <ChatPage />
            </PrivateRoute>
          }
        />
        <Route
          path="/files"
          element={
            <PrivateRoute>
              <FilesPage />
            </PrivateRoute>
          }
        />
        <Route
          path="/admin"
          element={
            <PrivateRoute>
              <AdminPage />
            </PrivateRoute>
          }
        />
        <Route
          path="/aiops"
          element={
            <PrivateRoute>
              <AiOpsWorkbenchPage />
            </PrivateRoute>
          }
        />
        <Route path="*" element={<Navigate to="/chat" replace />} />
      </Routes>
    </BrowserRouter>
  </React.StrictMode>
)
