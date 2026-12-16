import React, { useEffect, useState } from 'react'
import {
  AlertTriangle,
  Cpu,
  Moon,
  RefreshCw,
  Settings,
  Sun,
  Trash2,
  X,
} from 'lucide-react'

export function SettingsModal({
  open,
  initialTab = 'settings',
  onClose,
  settings,
  onSaveSettings,
  geminiStatus,
  selectedGeminiModel,
  onSelectGeminiModel,
  onCheckGemini,
  backendUser,
  onOpenAuthModal,
  onBackendLogout,
  voices,
  user,
  onUpdateProfile,
  onClearHistory,
  onClearAllDocuments,
}) {
  const [tab, setTab] = useState(initialTab)
  const [form, setForm] = useState(settings)
  const [profileName, setProfileName] = useState(user?.full_name || '')
  const [confirmClear, setConfirmClear] = useState(false)
  const [confirmClearDocs, setConfirmClearDocs] = useState(false)
  const [saving, setSaving] = useState(false)
  const [statusMsg, setStatusMsg] = useState('')
  const [error, setError] = useState('')

  useEffect(() => {
    setTab(initialTab)
    setForm(settings)
    setProfileName(user?.full_name || '')
    setStatusMsg('')
    setError('')
  }, [open, initialTab, settings, user])

  if (!open) return null

  const handleSave = async (e) => {
    e.preventDefault()
    setSaving(true)
    setError('')
    setStatusMsg('')
    try {
      await onSaveSettings(form)
      setStatusMsg('Settings saved.')
    } catch (err) {
      setError(err.message || 'Failed to save settings.')
    } finally {
      setSaving(false)
    }
  }

  const handleProfileSave = async (e) => {
    e.preventDefault()
    setSaving(true)
    setError('')
    setStatusMsg('')
    try {
      await onUpdateProfile({ full_name: profileName.trim() || 'AIVORA Explorer' })
      setStatusMsg('Profile updated.')
    } catch (err) {
      setError(err.message || 'Failed to update profile.')
    } finally {
      setSaving(false)
    }
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/65 backdrop-blur-sm">
      <div className="w-full max-w-2xl max-h-[88vh] flex flex-col rounded-2xl border border-slate-200 dark:border-[#1e2943] bg-white dark:bg-[#0b1120] shadow-2xl overflow-hidden animate-fade-in">
        <div className="flex items-center justify-between px-5 py-4 border-b border-slate-200 dark:border-[#1e2943]">
          <div className="flex items-center gap-3">
            <Settings className="w-4 h-4 text-cyan-400" />
            <div className="flex gap-1 bg-slate-100 dark:bg-[#11182c] p-1 rounded-xl">
              <button
                type="button"
                onClick={() => setTab('settings')}
                className={`px-3 py-1 rounded-lg text-xs font-medium transition-colors ${
                  tab === 'settings'
                    ? 'bg-white dark:bg-[#1a2440] text-cyan-500 shadow-sm'
                    : 'text-slate-500 dark:text-slate-400'
                }`}
              >
                Preferences & Gemini AI
              </button>
              <button
                type="button"
                onClick={() => setTab('profile')}
                className={`px-3 py-1 rounded-lg text-xs font-medium transition-colors ${
                  tab === 'profile'
                    ? 'bg-white dark:bg-[#1a2440] text-cyan-500 shadow-sm'
                    : 'text-slate-500 dark:text-slate-400'
                }`}
              >
                Profile & Data
              </button>
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="p-1.5 rounded-lg text-slate-400 hover:text-slate-200 hover:bg-slate-100 dark:hover:bg-slate-800"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        <div className="p-5 overflow-y-auto space-y-4">
          {statusMsg && (
            <div className="p-3 rounded-xl bg-emerald-500/10 border border-emerald-500/30 text-xs text-emerald-400">
              {statusMsg}
            </div>
          )}
          {error && (
            <div className="p-3 rounded-xl bg-rose-500/10 border border-rose-500/30 text-xs text-rose-400">
              {error}
            </div>
          )}

          {tab === 'settings' ? (
            <form onSubmit={handleSave} className="space-y-4">
              {/* Theme */}
              <div className="flex items-center justify-between p-3.5 rounded-xl border border-slate-200 dark:border-[#1e2943] bg-slate-50 dark:bg-[#11182c]/60">
                <div>
                  <div className="text-sm font-medium">Appearance Theme</div>
                  <div className="text-xs text-slate-400">
                    Dark navy theme by default or optional light mode
                  </div>
                </div>
                <div className="flex gap-1.5">
                  <button
                    type="button"
                    onClick={() => setForm({ ...form, theme: 'dark' })}
                    className={`inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium border ${
                      form.theme === 'dark'
                        ? 'border-cyan-500 bg-cyan-500/15 text-cyan-300'
                        : 'border-slate-300 dark:border-slate-700 text-slate-400'
                    }`}
                  >
                    <Moon className="w-3.5 h-3.5" /> Dark
                  </button>
                  <button
                    type="button"
                    onClick={() => setForm({ ...form, theme: 'light' })}
                    className={`inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium border ${
                      form.theme === 'light'
                        ? 'border-cyan-500 bg-cyan-500/15 text-cyan-600'
                        : 'border-slate-300 dark:border-slate-700 text-slate-400'
                    }`}
                  >
                    <Sun className="w-3.5 h-3.5" /> Light
                  </button>
                </div>
              </div>

              {/* Google Gemini Configuration & Status */}
              <div className="p-3.5 rounded-xl border border-slate-200 dark:border-[#1e2943] bg-slate-50 dark:bg-[#11182c]/60 space-y-2.5">
                <div className="flex items-center justify-between gap-2">
                  <div className="text-sm font-medium flex items-center gap-2">
                    <Cpu className="w-4 h-4 text-violet-400" />
                    Google Gemini AI (Backend API)
                  </div>
                  <div className="flex items-center gap-2">
                    <span
                      className={`text-[11px] px-2 py-0.5 rounded-full ${
                        geminiStatus?.state === 'connected'
                          ? 'bg-emerald-500/15 text-emerald-400'
                          : geminiStatus?.state === 'rate_limited' ||
                            geminiStatus?.state === 'checking'
                          ? 'bg-amber-500/15 text-amber-400'
                          : 'bg-rose-500/15 text-rose-400'
                      }`}
                    >
                      {geminiStatus?.state === 'connected'
                        ? 'Gemini Connected'
                        : geminiStatus?.state === 'checking'
                        ? 'Checking...'
                        : geminiStatus?.state === 'rate_limited'
                        ? 'Rate Limited'
                        : geminiStatus?.state === 'auth_error'
                        ? 'Invalid Key'
                        : geminiStatus?.state === 'not_configured'
                        ? 'Key Not Set'
                        : 'Unavailable'}
                    </span>
                    <button
                      type="button"
                      onClick={onCheckGemini}
                      className="inline-flex items-center gap-1 px-2 py-0.5 rounded-lg border border-slate-300 dark:border-slate-700 text-[11px] hover:border-violet-400"
                    >
                      <RefreshCw
                        className={`w-3 h-3 ${
                          geminiStatus?.state === 'checking' ? 'animate-spin' : ''
                        }`}
                      />
                      Check
                    </button>
                  </div>
                </div>

                {geminiStatus?.message && (
                  <div className="text-xs text-slate-400">{geminiStatus.message}</div>
                )}

                <div>
                  <label className="text-[11px] text-slate-400 block mb-1">
                    Gemini Text Model
                  </label>
                  <select
                    value={selectedGeminiModel}
                    onChange={(e) => {
                      onSelectGeminiModel?.(e.target.value)
                      setForm({ ...form, preferred_gemini_model: e.target.value })
                    }}
                    className="w-full px-3 py-2 rounded-xl text-xs bg-white dark:bg-[#0b1120] border border-slate-300 dark:border-[#1e2943] text-slate-900 dark:text-slate-100"
                  >
                    {(geminiStatus?.models?.length > 0
                      ? geminiStatus.models
                      : [
                          {
                            name: 'gemini-3.1-flash-lite',
                            display_name: 'Gemini 3.1 Flash-Lite (Primary)',
                          },
                          {
                            name: 'gemini-3.5-flash-lite',
                            display_name: 'Gemini 3.5 Flash-Lite',
                          },
                          { name: 'gemini-3.8-flash', display_name: 'Gemini 3.8 Flash' },
                        ]
                    ).map((m) => (
                      <option key={m.name} value={m.name}>
                        {m.display_name ? `${m.display_name} (${m.name})` : m.name}
                      </option>
                    ))}
                  </select>
                </div>

                <div>
                  <label className="text-[11px] text-slate-400 block mb-1">
                    Cloudflare Image Model (Workers AI)
                  </label>
                  <input
                    type="text"
                    readOnly
                    value={
                      geminiStatus?.imageModel ||
                      form.preferred_cloudflare_image_model ||
                      '@cf/black-forest-labs/flux-1-schnell'
                    }
                    className="w-full px-3 py-1.5 rounded-xl text-xs bg-white/60 dark:bg-[#0b1120] border border-slate-300 dark:border-[#1e2943] text-slate-700 dark:text-slate-300 font-mono"
                  />
                </div>

                <div className="flex flex-wrap items-center justify-between gap-2 pt-1 text-xs">
                  <span className="text-slate-400">
                    Backend session:{' '}
                    <span className="text-slate-200 font-medium">
                      {backendUser
                        ? `Signed in as ${backendUser.username}`
                        : 'Automatic guest session on chat'}
                    </span>
                  </span>
                  {backendUser ? (
                    <button
                      type="button"
                      onClick={onBackendLogout}
                      className="px-3 py-1 rounded-lg border border-slate-300 dark:border-slate-700 hover:border-rose-400 text-xs"
                    >
                      Sign Out
                    </button>
                  ) : (
                    <button
                      type="button"
                      onClick={onOpenAuthModal}
                      className="px-3 py-1 rounded-lg bg-violet-600 hover:bg-violet-500 text-white text-xs font-medium"
                    >
                      Sign In / Register Account
                    </button>
                  )}
                </div>
              </div>

              {/* Language & Response Style */}
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                <div className="p-3.5 rounded-xl border border-slate-200 dark:border-[#1e2943] bg-slate-50 dark:bg-[#11182c]/60 space-y-1.5">
                  <label className="text-xs font-medium">Response Language</label>
                  <select
                    value={form.language}
                    onChange={(e) => setForm({ ...form, language: e.target.value })}
                    className="w-full px-3 py-2 rounded-xl text-xs bg-white dark:bg-[#0b1120] border border-slate-300 dark:border-[#1e2943]"
                  >
                    <option value="auto">Auto-detect</option>
                    <option value="en">English</option>
                    <option value="hi">Hindi (हिन्दी)</option>
                    <option value="kn">Kannada (ಕನ್ನಡ)</option>
                    <option value="es">Spanish</option>
                    <option value="fr">French</option>
                    <option value="de">German</option>
                  </select>
                </div>

                <div className="p-3.5 rounded-xl border border-slate-200 dark:border-[#1e2943] bg-slate-50 dark:bg-[#11182c]/60 space-y-1.5">
                  <label className="text-xs font-medium">Response Style</label>
                  <select
                    value={form.response_style}
                    onChange={(e) => setForm({ ...form, response_style: e.target.value })}
                    className="w-full px-3 py-2 rounded-xl text-xs bg-white dark:bg-[#0b1120] border border-slate-300 dark:border-[#1e2943]"
                  >
                    <option value="balanced">Balanced</option>
                    <option value="concise">Concise & Direct</option>
                    <option value="detailed">Detailed & Explanatory</option>
                    <option value="technical">Technical / Engineering</option>
                  </select>
                </div>
              </div>

              {/* Memory & Voice Controls */}
              <div className="p-3.5 rounded-xl border border-slate-200 dark:border-[#1e2943] bg-slate-50 dark:bg-[#11182c]/60 space-y-3">
                <label className="flex items-center justify-between text-xs cursor-pointer">
                  <span>Enable Long-Term Memory retrieval</span>
                  <input
                    type="checkbox"
                    checked={form.memory_enabled}
                    onChange={(e) =>
                      setForm({ ...form, memory_enabled: e.target.checked })
                    }
                    className="rounded text-cyan-500"
                  />
                </label>

                <label className="flex items-center justify-between text-xs cursor-pointer">
                  <span>Auto-play Text-to-Speech on responses</span>
                  <input
                    type="checkbox"
                    checked={form.voice_auto_speak}
                    onChange={(e) =>
                      setForm({ ...form, voice_auto_speak: e.target.checked })
                    }
                    className="rounded text-cyan-500"
                  />
                </label>

                <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 pt-1">
                  <div>
                    <label className="text-[11px] text-slate-400 block mb-1">
                      Voice Playback Rate ({form.voice_rate}x)
                    </label>
                    <input
                      type="range"
                      min="0.7"
                      max="1.5"
                      step="0.1"
                      value={form.voice_rate}
                      onChange={(e) =>
                        setForm({ ...form, voice_rate: parseFloat(e.target.value) })
                      }
                      className="w-full accent-cyan-500"
                    />
                  </div>
                  <div>
                    <label className="text-[11px] text-slate-400 block mb-1">
                      TTS Voice
                    </label>
                    <select
                      value={form.voice_uri || ''}
                      onChange={(e) => setForm({ ...form, voice_uri: e.target.value })}
                      className="w-full px-2.5 py-1.5 rounded-lg text-xs bg-white dark:bg-[#0b1120] border border-slate-300 dark:border-[#1e2943]"
                    >
                      <option value="">System Default</option>
                      {voices.slice(0, 20).map((v) => (
                        <option key={v.voiceURI} value={v.voiceURI}>
                          {v.name} ({v.lang})
                        </option>
                      ))}
                    </select>
                  </div>
                </div>
              </div>

              <div className="flex justify-end">
                <button
                  type="submit"
                  disabled={saving}
                  className="px-5 py-2 rounded-xl bg-gradient-to-r from-cyan-500 to-blue-600 text-white text-xs font-medium hover:from-cyan-400 hover:to-blue-500 disabled:opacity-50"
                >
                  {saving ? 'Saving...' : 'Save Settings'}
                </button>
              </div>
            </form>
          ) : (
            <div className="space-y-4">
              <form
                onSubmit={handleProfileSave}
                className="p-4 rounded-xl border border-slate-200 dark:border-[#1e2943] bg-slate-50 dark:bg-[#11182c]/60 space-y-3"
              >
                <div className="text-sm font-medium">AIVORA Profile</div>
                <p className="text-xs text-slate-400">
                  Your local workspace history and documents remain private in IndexedDB, while Gemini inference runs securely on the backend.
                </p>
                <div>
                  <label className="text-xs text-slate-400 block mb-1">Display Name</label>
                  <input
                    type="text"
                    value={profileName}
                    onChange={(e) => setProfileName(e.target.value)}
                    className="w-full px-3 py-2 rounded-lg text-xs bg-white dark:bg-[#0b1120] border border-slate-300 dark:border-[#1e2943]"
                  />
                </div>
                <div className="flex justify-end">
                  <button
                    type="submit"
                    disabled={saving}
                    className="px-4 py-2 rounded-xl bg-cyan-600 hover:bg-cyan-500 text-white text-xs font-medium"
                  >
                    Update Profile
                  </button>
                </div>
              </form>

              <div className="p-4 rounded-xl border border-amber-500/30 bg-amber-500/5 space-y-2">
                <div className="text-sm font-medium text-amber-400">
                  Clear Conversation History
                </div>
                <p className="text-xs text-slate-400">
                  Permanently deletes all chats and messages stored in your browser.
                </p>
                {!confirmClear ? (
                  <button
                    type="button"
                    onClick={() => setConfirmClear(true)}
                    className="inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-lg bg-amber-500/15 text-amber-400 hover:bg-amber-500/25 text-xs font-medium"
                  >
                    <Trash2 className="w-3.5 h-3.5" />
                    Clear All Conversations
                  </button>
                ) : (
                  <div className="flex items-center gap-2">
                    <button
                      type="button"
                      onClick={async () => {
                        await onClearHistory()
                        setConfirmClear(false)
                        setStatusMsg('Conversation history cleared.')
                      }}
                      className="px-3.5 py-1.5 rounded-lg bg-amber-600 text-white text-xs font-medium"
                    >
                      Confirm Clear Chats
                    </button>
                    <button
                      type="button"
                      onClick={() => setConfirmClear(false)}
                      className="px-3 py-1.5 rounded-lg bg-slate-700 text-slate-200 text-xs"
                    >
                      Cancel
                    </button>
                  </div>
                )}
              </div>

              <div className="p-4 rounded-xl border border-rose-500/30 bg-rose-500/5 space-y-2">
                <div className="text-sm font-medium text-rose-400 flex items-center gap-1.5">
                  <AlertTriangle className="w-4 h-4" />
                  Delete All Uploaded Documents
                </div>
                <p className="text-xs text-slate-400">
                  Removes all uploaded PDF, DOCX, TXT files and indexed chunks.
                </p>
                {!confirmClearDocs ? (
                  <button
                    type="button"
                    onClick={() => setConfirmClearDocs(true)}
                    className="inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-lg bg-rose-500/15 text-rose-400 hover:bg-rose-500/25 text-xs font-medium"
                  >
                    <Trash2 className="w-3.5 h-3.5" />
                    Delete All Documents
                  </button>
                ) : (
                  <div className="flex items-center gap-2">
                    <button
                      type="button"
                      onClick={async () => {
                        await onClearAllDocuments()
                        setConfirmClearDocs(false)
                        setStatusMsg('All uploaded documents removed.')
                      }}
                      className="px-3.5 py-1.5 rounded-lg bg-rose-600 text-white text-xs font-medium"
                    >
                      Confirm Delete Docs
                    </button>
                    <button
                      type="button"
                      onClick={() => setConfirmClearDocs(false)}
                      className="px-3 py-1.5 rounded-lg bg-slate-700 text-slate-200 text-xs"
                    >
                      Cancel
                    </button>
                  </div>
                )}
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  )
}
