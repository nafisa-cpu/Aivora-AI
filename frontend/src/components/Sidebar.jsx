import React from 'react'
import {
  Bookmark,
  ChevronLeft,
  ChevronRight,
  Database,
  FileText,
  MessageSquare,
  Plus,
  Search,
  Settings,
  Trash2,
  User,
  X,
} from 'lucide-react'
import { AivoraLogo } from './AivoraLogo'

export function Sidebar({
  collapsed,
  onToggleCollapse,
  mobileOpen,
  onCloseMobile,
  conversations,
  totalConversations,
  activeConversationId,
  onSelectConversation,
  onNewChat,
  onDeleteConversation,
  onToggleSaveConversation,
  searchQuery,
  onSearchChange,
  filterSaved,
  onFilterSavedChange,
  hasMoreConversations,
  onLoadMoreConversations,
  onOpenPanel,
  user,
}) {
  return (
    <>
      {mobileOpen && (
        <div
          className="fixed inset-0 z-30 bg-black/60 backdrop-blur-sm lg:hidden"
          onClick={onCloseMobile}
        />
      )}

      <aside
        className={`fixed lg:static inset-y-0 left-0 z-40 flex flex-col border-r border-slate-200 dark:border-[#1e2943] bg-white/95 dark:bg-[#080d1a]/95 backdrop-blur-xl transition-all duration-200 ${
          mobileOpen ? 'translate-x-0' : '-translate-x-full lg:translate-x-0'
        } ${collapsed ? 'lg:w-[74px]' : 'w-72'}`}
      >
        {/* Top Brand + Collapse */}
        <div className="flex items-center justify-between px-3.5 py-3.5 border-b border-slate-200 dark:border-[#1e2943]">
          {!collapsed ? (
            <AivoraLogo size={32} showText showTagline={false} />
          ) : (
            <button
              type="button"
              onClick={onToggleCollapse}
              title="Expand Sidebar"
              className="mx-auto"
            >
              <AivoraLogo size={32} showText={false} />
            </button>
          )}

          <div className="flex items-center gap-1">
            {!collapsed && (
              <button
                type="button"
                onClick={onToggleCollapse}
                title="Collapse Sidebar"
                className="hidden lg:inline-flex p-1.5 rounded-lg text-slate-400 hover:text-cyan-400 hover:bg-slate-100 dark:hover:bg-slate-800/70 transition-colors"
              >
                <ChevronLeft className="w-4 h-4" />
              </button>
            )}
            <button
              type="button"
              onClick={onCloseMobile}
              title="Close Menu"
              className="lg:hidden p-1.5 rounded-lg text-slate-400 hover:text-cyan-400"
            >
              <X className="w-4 h-4" />
            </button>
          </div>
        </div>

        {collapsed && (
          <div className="hidden lg:flex justify-center pt-2">
            <button
              type="button"
              onClick={onToggleCollapse}
              title="Expand Sidebar"
              className="p-1.5 rounded-lg text-slate-400 hover:text-cyan-400 hover:bg-slate-100 dark:hover:bg-slate-800/70 transition-colors"
            >
              <ChevronRight className="w-4 h-4" />
            </button>
          </div>
        )}

        {/* New Chat Button */}
        <div className="p-3">
          <button
            type="button"
            onClick={() => {
              onNewChat()
              onCloseMobile()
            }}
            title="New Chat"
            className={`w-full flex items-center justify-center gap-2 rounded-xl py-2.5 px-3 font-medium text-sm text-white bg-gradient-to-r from-cyan-500 via-blue-600 to-violet-600 hover:from-cyan-400 hover:via-blue-500 hover:to-violet-500 shadow-md shadow-cyan-500/15 transition-all ${
              collapsed ? 'px-0' : ''
            }`}
          >
            <Plus className="w-4 h-4 shrink-0" />
            {!collapsed && <span>New Chat</span>}
          </button>
        </div>

        {/* Search & Filter Tabs */}
        {!collapsed && (
          <div className="px-3 pb-2 space-y-2">
            <div className="relative">
              <Search className="w-3.5 h-3.5 text-slate-400 absolute left-3 top-1/2 -translate-y-1/2" />
              <input
                type="text"
                value={searchQuery}
                onChange={(e) => onSearchChange(e.target.value)}
                placeholder="Search conversations..."
                className="w-full pl-8 pr-3 py-1.5 text-xs rounded-lg bg-slate-100 dark:bg-[#11182c] border border-slate-200 dark:border-[#1e2943] text-slate-800 dark:text-slate-200 placeholder-slate-400 focus:outline-none focus:border-cyan-500"
              />
            </div>

            <div className="grid grid-cols-2 gap-1 p-1 rounded-lg bg-slate-100 dark:bg-[#0f1629] border border-slate-200 dark:border-[#1e2943]">
              <button
                type="button"
                onClick={() => onFilterSavedChange(false)}
                className={`py-1 rounded-md text-xs font-medium transition-colors ${
                  !filterSaved
                    ? 'bg-white dark:bg-[#1a2440] text-cyan-600 dark:text-cyan-300 shadow-sm'
                    : 'text-slate-500 dark:text-slate-400 hover:text-slate-700 dark:hover:text-slate-200'
                }`}
              >
                Recent
              </button>
              <button
                type="button"
                onClick={() => onFilterSavedChange(true)}
                className={`py-1 rounded-md text-xs font-medium transition-colors ${
                  filterSaved
                    ? 'bg-white dark:bg-[#1a2440] text-cyan-600 dark:text-cyan-300 shadow-sm'
                    : 'text-slate-500 dark:text-slate-400 hover:text-slate-700 dark:hover:text-slate-200'
                }`}
              >
                Saved
              </button>
            </div>
          </div>
        )}

        {/* Conversations List */}
        <div className="flex-1 overflow-y-auto px-2 py-1 space-y-1">
          {!collapsed && (
            <div className="px-2 py-1 text-[11px] font-semibold uppercase tracking-wider text-slate-400 flex items-center justify-between">
              <span>{filterSaved ? 'Saved Conversations' : 'Recent Conversations'}</span>
              <span>{totalConversations}</span>
            </div>
          )}

          {conversations.length === 0 ? (
            !collapsed && (
              <div className="px-3 py-6 text-center text-xs text-slate-400">
                {filterSaved
                  ? 'No saved conversations yet.'
                  : searchQuery
                  ? 'No conversations match your search.'
                  : 'Start a new conversation to see it here.'}
              </div>
            )
          ) : (
            conversations.map((conv) => {
              const active = conv.id === activeConversationId
              return (
                <div
                  key={conv.id}
                  onClick={() => {
                    onSelectConversation(conv.id)
                    onCloseMobile()
                  }}
                  title={conv.title}
                  className={`group flex items-center gap-2.5 px-2.5 py-2 rounded-xl cursor-pointer transition-all ${
                    active
                      ? 'bg-cyan-500/12 dark:bg-cyan-500/15 border border-cyan-500/30 text-cyan-700 dark:text-cyan-200'
                      : 'border border-transparent hover:bg-slate-100 dark:hover:bg-[#11182c] text-slate-700 dark:text-slate-300'
                  } ${collapsed ? 'justify-center' : ''}`}
                >
                  <MessageSquare
                    className={`w-4 h-4 shrink-0 ${
                      active ? 'text-cyan-400' : 'text-slate-400'
                    }`}
                  />
                  {!collapsed && (
                    <>
                      <span className="flex-1 truncate text-xs font-medium">
                        {conv.title || 'New Conversation'}
                      </span>
                      <div className="flex items-center gap-0.5 opacity-0 group-hover:opacity-100 transition-opacity">
                        <button
                          type="button"
                          onClick={(e) => {
                            e.stopPropagation()
                            onToggleSaveConversation(conv)
                          }}
                          title={conv.is_saved ? 'Unsave conversation' : 'Save conversation'}
                          className={`p-1 rounded hover:bg-slate-200 dark:hover:bg-slate-700 ${
                            conv.is_saved ? 'text-cyan-400 opacity-100' : 'text-slate-400'
                          }`}
                        >
                          <Bookmark className="w-3.5 h-3.5" fill={conv.is_saved ? 'currentColor' : 'none'} />
                        </button>
                        <button
                          type="button"
                          onClick={(e) => {
                            e.stopPropagation()
                            onDeleteConversation(conv.id)
                          }}
                          title="Delete conversation"
                          className="p-1 rounded text-slate-400 hover:text-rose-400 hover:bg-slate-200 dark:hover:bg-slate-700"
                        >
                          <Trash2 className="w-3.5 h-3.5" />
                        </button>
                      </div>
                    </>
                  )}
                </div>
              )
            })
          )}

          {!collapsed && hasMoreConversations && (
            <button
              type="button"
              onClick={onLoadMoreConversations}
              className="w-full py-1.5 text-xs text-cyan-500 hover:text-cyan-400 font-medium"
            >
              Load older conversations...
            </button>
          )}
        </div>

        {/* Bottom Workspace Navigation */}
        <div className="p-2.5 border-t border-slate-200 dark:border-[#1e2943] space-y-1">
          <SidebarNavButton
            icon={FileText}
            label="Uploaded Files"
            collapsed={collapsed}
            onClick={() => {
              onOpenPanel('documents')
              onCloseMobile()
            }}
          />
          <SidebarNavButton
            icon={Database}
            label="Memory"
            collapsed={collapsed}
            onClick={() => {
              onOpenPanel('memory')
              onCloseMobile()
            }}
          />
          <SidebarNavButton
            icon={Settings}
            label="Settings"
            collapsed={collapsed}
            onClick={() => {
              onOpenPanel('settings')
              onCloseMobile()
            }}
          />
          <SidebarNavButton
            icon={User}
            label={user?.full_name || user?.username || 'User Profile'}
            sublabel={!collapsed ? user?.email : ''}
            collapsed={collapsed}
            onClick={() => {
              onOpenPanel('profile')
              onCloseMobile()
            }}
          />
        </div>
      </aside>
    </>
  )
}

function SidebarNavButton({ icon: Icon, label, sublabel, collapsed, onClick }) {
  return (
    <button
      type="button"
      onClick={onClick}
      title={label}
      className={`w-full flex items-center gap-2.5 px-2.5 py-2 rounded-xl text-slate-600 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-[#11182c] hover:text-cyan-600 dark:hover:text-cyan-300 transition-colors ${
        collapsed ? 'justify-center' : ''
      }`}
    >
      <Icon className="w-4 h-4 shrink-0" />
      {!collapsed && (
        <div className="flex-1 text-left min-w-0">
          <div className="text-xs font-medium truncate">{label}</div>
          {sublabel && <div className="text-[10px] text-slate-400 truncate">{sublabel}</div>}
        </div>
      )}
    </button>
  )
}
