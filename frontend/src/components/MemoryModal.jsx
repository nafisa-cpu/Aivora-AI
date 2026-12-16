import React, { useState } from 'react'
import { Database, Edit3, Plus, ShieldCheck, Trash2, X } from 'lucide-react'
import { browserDb } from '../services/browserDb'

export function MemoryModal({ open, onClose, memories, onRefreshMemories }) {
  const [content, setContent] = useState('')
  const [category, setCategory] = useState('preference')
  const [editingId, setEditingId] = useState(null)
  const [editText, setEditText] = useState('')
  const [error, setError] = useState('')

  if (!open) return null

  const handleAdd = async (e) => {
    e.preventDefault()
    if (!content.trim()) return
    setError('')
    try {
      await browserDb.createMemory({ content: content.trim(), category })
      setContent('')
      await onRefreshMemories()
    } catch (err) {
      setError(err.message || 'Could not save memory.')
    }
  }

  const handleSaveEdit = async (id) => {
    if (!editText.trim()) return
    setError('')
    try {
      await browserDb.updateMemory(id, { content: editText.trim() })
      setEditingId(null)
      setEditText('')
      await onRefreshMemories()
    } catch (err) {
      setError(err.message || 'Could not update memory.')
    }
  }

  const handleDelete = async (id) => {
    setError('')
    try {
      await browserDb.deleteMemory(id)
      await onRefreshMemories()
    } catch (err) {
      setError(err.message || 'Could not delete memory.')
    }
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/65 backdrop-blur-sm">
      <div className="w-full max-w-2xl max-h-[85vh] flex flex-col rounded-2xl border border-slate-200 dark:border-[#1e2943] bg-white dark:bg-[#0b1120] shadow-2xl overflow-hidden animate-fade-in">
        <div className="flex items-center justify-between px-5 py-4 border-b border-slate-200 dark:border-[#1e2943]">
          <div>
            <h2 className="text-base font-semibold text-slate-900 dark:text-slate-100 flex items-center gap-2">
              <Database className="w-4 h-4 text-cyan-400" />
              AIVORA Long-Term Memory
            </h2>
            <p className="text-xs text-slate-500 dark:text-slate-400 mt-0.5">
              User-approved preferences and facts isolated to your account. Sensitive personal data is never stored automatically.
            </p>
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
          <div className="flex items-center gap-2 p-3 rounded-xl bg-cyan-500/10 border border-cyan-500/25 text-xs text-cyan-700 dark:text-cyan-200">
            <ShieldCheck className="w-4 h-4 text-cyan-400 shrink-0" />
            <span>
              Short-term memory retains active conversation context within the model window. Long-term memories below are injected only when relevant and editable anytime.
            </span>
          </div>

          {error && (
            <div className="p-3 rounded-xl bg-rose-500/10 border border-rose-500/30 text-xs text-rose-400">
              {error}
            </div>
          )}

          <form onSubmit={handleAdd} className="flex flex-col sm:flex-row gap-2">
            <select
              value={category}
              onChange={(e) => setCategory(e.target.value)}
              className="px-3 py-2 rounded-xl text-xs bg-slate-100 dark:bg-[#11182c] border border-slate-200 dark:border-[#1e2943] text-slate-800 dark:text-slate-200"
            >
              <option value="preference">Preference</option>
              <option value="fact">Fact</option>
              <option value="project">Project Context</option>
              <option value="summary">Conversation Summary</option>
            </select>
            <input
              type="text"
              value={content}
              onChange={(e) => setContent(e.target.value)}
              placeholder="Add a preference or useful fact (e.g., I prefer Python type hints)..."
              className="flex-1 px-3 py-2 rounded-xl text-xs bg-slate-100 dark:bg-[#11182c] border border-slate-200 dark:border-[#1e2943] text-slate-800 dark:text-slate-200 focus:outline-none focus:border-cyan-500"
            />
            <button
              type="submit"
              className="inline-flex items-center justify-center gap-1.5 px-4 py-2 rounded-xl bg-cyan-600 hover:bg-cyan-500 text-white text-xs font-medium"
            >
              <Plus className="w-3.5 h-3.5" />
              Save
            </button>
          </form>

          <div className="space-y-2">
            {memories.length === 0 ? (
              <div className="py-8 text-center text-xs text-slate-400 border border-dashed border-slate-300 dark:border-slate-700 rounded-xl">
                No long-term memories saved yet.
              </div>
            ) : (
              memories.map((mem) => (
                <div
                  key={mem.id}
                  className="p-3 rounded-xl border border-slate-200 dark:border-[#1e2943] bg-slate-50 dark:bg-[#11182c]/70 flex items-start justify-between gap-3"
                >
                  <div className="flex-1 min-w-0">
                    <span className="inline-block px-2 py-0.5 rounded-full text-[10px] uppercase tracking-wider font-semibold bg-violet-500/15 text-violet-400 mb-1">
                      {mem.category}
                    </span>
                    {editingId === mem.id ? (
                      <div className="flex gap-2 mt-1">
                        <input
                          type="text"
                          value={editText}
                          onChange={(e) => setEditText(e.target.value)}
                          className="flex-1 px-2.5 py-1.5 rounded-lg text-xs bg-white dark:bg-[#0b1120] border border-cyan-500 text-slate-900 dark:text-slate-100"
                        />
                        <button
                          type="button"
                          onClick={() => handleSaveEdit(mem.id)}
                          className="px-2.5 py-1 rounded-lg text-xs bg-cyan-600 text-white"
                        >
                          Save
                        </button>
                        <button
                          type="button"
                          onClick={() => setEditingId(null)}
                          className="px-2.5 py-1 rounded-lg text-xs bg-slate-700 text-slate-200"
                        >
                          Cancel
                        </button>
                      </div>
                    ) : (
                      <p className="text-xs sm:text-sm text-slate-800 dark:text-slate-200 break-words">
                        {mem.content}
                      </p>
                    )}
                  </div>

                  {editingId !== mem.id && (
                    <div className="flex items-center gap-1 shrink-0">
                      <button
                        type="button"
                        onClick={() => {
                          setEditingId(mem.id)
                          setEditText(mem.content)
                        }}
                        title="Edit memory"
                        className="p-1.5 rounded-lg text-slate-400 hover:text-cyan-400 hover:bg-slate-200 dark:hover:bg-slate-800"
                      >
                        <Edit3 className="w-3.5 h-3.5" />
                      </button>
                      <button
                        type="button"
                        onClick={() => handleDelete(mem.id)}
                        title="Delete memory"
                        className="p-1.5 rounded-lg text-slate-400 hover:text-rose-400 hover:bg-slate-200 dark:hover:bg-slate-800"
                      >
                        <Trash2 className="w-3.5 h-3.5" />
                      </button>
                    </div>
                  )}
                </div>
              ))
            )}
          </div>
        </div>
      </div>
    </div>
  )
}
