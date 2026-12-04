"use client";

import { useSetAtom } from "jotai";
import { FolderSync, MessageCircleMore, SquarePen } from "lucide-react";
import { useParams } from "next/navigation";
import { useTranslations } from "next-intl";
import { type ReactNode, useMemo, useState } from "react";
import { watchedFoldersRefreshAtom } from "@/atoms/documents/folder.atoms";
import { FolderWatchDialog } from "@/components/sources/FolderWatchDialog";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { useIsAnonymous } from "@/contexts/anonymous-mode";
import { useLoginGate } from "@/contexts/login-gate";
import { usePlatform } from "@/hooks/use-platform";
import { getWorkspaceIdNumber } from "@/lib/route-params";
import { cn } from "@/lib/utils";
import { SIDEBAR_MIN_WIDTH } from "../../sidebar-preferences";
import type { ChatItem, NavItem, PageUsage, User, Workspace } from "../../types/layout.types";
import { ChatListItem } from "./ChatListItem";
import { NavSection } from "./NavSection";
import { SidebarButton } from "./SidebarButton";
import { SidebarCollapseButton } from "./SidebarCollapseButton";
import { SidebarHeader } from "./SidebarHeader";
import { SidebarSection } from "./SidebarSection";
import { SidebarUserProfile } from "./SidebarUserProfile";

const CHAT_LIST_SKELETON_WIDTHS = ["w-[78%]", "w-[64%]", "w-[86%]", "w-[58%]", "w-[72%]"];

function ChatListItemSkeleton({ widthClass }: { widthClass: string }) {
	return (
		<div className="group/item relative w-full">
			<div className="flex h-[32px] w-full items-center rounded-md px-2 py-1.5">
				<Skeleton className={cn("h-4 rounded", widthClass)} />
			</div>
		</div>
	);
}

function ChatListSkeletonRows() {
	return (
		<div className="flex flex-col gap-0.5">
			{CHAT_LIST_SKELETON_WIDTHS.map((widthClass) => (
				<ChatListItemSkeleton key={widthClass} widthClass={widthClass} />
			))}
		</div>
	);
}

interface SidebarProps {
	workspace: Workspace | null;
	isCollapsed?: boolean;
	onToggleCollapse?: () => void;
	navItems: NavItem[];
	onNavItemClick?: (item: NavItem) => void;
	onPlaygroundItemClick?: (item: NavItem) => void;
	isPlaygroundSidebarOpen?: boolean;
	chats: ChatItem[];
	activeChatId?: number | null;
	onNewChat: () => void;
	onChatSelect: (chat: ChatItem) => void;
	onChatPrefetch?: (chat: ChatItem) => void;
	onChatRename?: (chat: ChatItem) => void;
	onChatDelete?: (chat: ChatItem) => void;
	onChatArchive?: (chat: ChatItem) => void;
	onChatsClick?: () => void;
	onViewAllChats?: () => void;
	isAllChatsActive?: boolean;
	user: User;
	onSettings?: () => void;
	onManageMembers?: () => void;
	onUserSettings?: () => void;
	onAnnouncements?: () => void;
	onNavigate?: () => void;
	announcementUnreadCount?: number;
	onLogout?: () => void;
	pageUsage?: PageUsage;
	theme?: string;
	setTheme?: (theme: "light" | "dark" | "system") => void;
	className?: string;
	isLoadingChats?: boolean;
	disableTooltips?: boolean;
	sidebarWidth?: number;
	isResizing?: boolean;
	renderUserProfile?: boolean;
	renderCollapseButton?: boolean;
	collapsedHeaderContent?: ReactNode;
}

export function Sidebar({
	workspace,
	isCollapsed = false,
	onToggleCollapse,
	navItems,
	onNavItemClick,
	chats,
	activeChatId,
	onNewChat,
	onChatSelect,
	onChatPrefetch,
	onChatRename,
	onChatDelete,
	onChatArchive,
	onChatsClick,
	onViewAllChats,
	isAllChatsActive = false,
	user,
	onSettings,
	onManageMembers,
	onUserSettings,
	onAnnouncements,
	announcementUnreadCount = 0,
	onLogout,
	theme,
	setTheme,
	className,
	isLoadingChats = false,
	disableTooltips = false,
	sidebarWidth = SIDEBAR_MIN_WIDTH,
	isResizing = false,
	renderUserProfile = true,
	renderCollapseButton = true,
	collapsedHeaderContent,
}: SidebarProps) {
	const t = useTranslations("sidebar");
	const [openDropdownChatId, setOpenDropdownChatId] = useState<number | null>(null);
	const [isSidebarNavScrolled, setIsSidebarNavScrolled] = useState(false);

	// Automations, Artifacts, and Playground are rendered explicitly right below
	// New Chat. Pull them out of the nav items list so they don't also appear
	// in the bottom NavSection. Documents is only present in navItems on mobile,
	// where it opens the Documents workspace destination.
	const documentsItem = useMemo(
		() => navItems.find((item) => item.url === "#documents" || item.url.endsWith("/documents")),
		[navItems]
	);
	const footerNavItems = useMemo(
		() =>
			navItems.filter(
				(item) =>
					item.url !== "#documents" &&
					!item.url.endsWith("/documents") &&
					!item.url.endsWith("/automations") &&
					!item.url.endsWith("/artifacts") &&
					!item.url.endsWith("/connectors") &&
					!item.url.endsWith("/playground")
			),
		[navItems]
	);

	const collapsedWidth = 51;

	return (
		<div
			className={cn(
				"relative flex h-full flex-col bg-panel text-sidebar-foreground overflow-hidden select-none",
				!isResizing && "transition-[width] duration-200 ease-out",
				className
			)}
			style={{ width: isCollapsed ? collapsedWidth : sidebarWidth }}
		>
			<div className="relative flex h-12 shrink-0 items-center gap-0 px-1">
				<div
					className={cn(
						"min-w-0 overflow-hidden",
						"transition-[max-width,opacity,margin-right] duration-200 ease-out",
						isCollapsed ? "max-w-0 opacity-0 mr-0" : "max-w-[400px] flex-1 opacity-100"
					)}
					aria-hidden={isCollapsed}
				>
					<SidebarHeader
						workspace={workspace}
						isCollapsed={false}
						onSettings={onSettings}
						onManageMembers={onManageMembers}
					/>
				</div>
				{collapsedHeaderContent ? (
					<div
						aria-hidden={!isCollapsed}
						className={cn(
							"pointer-events-none absolute inset-y-0 left-0 flex items-center justify-center transition-opacity duration-150",
							isCollapsed ? "opacity-100 delay-150" : "opacity-0"
						)}
						style={{ width: collapsedWidth }}
					>
						{collapsedHeaderContent}
					</div>
				) : null}
				{renderCollapseButton ? (
					<div className={cn("shrink-0", isCollapsed && "mx-auto")}>
						<SidebarCollapseButton
							isCollapsed={isCollapsed}
							onToggle={onToggleCollapse ?? (() => {})}
							disableTooltip={disableTooltips}
						/>
					</div>
				) : null}
			</div>

			<div
				className={cn(
					"relative z-10 flex flex-col gap-0.5 pt-1.5 pb-0 after:pointer-events-none after:absolute after:inset-x-0 after:top-full after:h-4 after:bg-gradient-to-b after:from-panel after:to-transparent after:transition-opacity",
					isSidebarNavScrolled ? "after:opacity-100" : "after:opacity-0"
				)}
			>
				<SidebarButton
					icon={SquarePen}
					label={t("new_chat")}
					onClick={onNewChat}
					isCollapsed={isCollapsed}
				/>
			</div>

			<div
				className="flex-1 w-full min-h-0 overflow-y-auto overflow-x-hidden scrollbar-thin scrollbar-thumb-muted-foreground/20 scrollbar-track-transparent"
				onScroll={(event) => setIsSidebarNavScrolled(event.currentTarget.scrollTop > 0)}
			>
				<div className="flex flex-col gap-0.5 pt-0.5 pb-1.5">
					{onChatsClick && (
						<SidebarButton
							icon={MessageCircleMore}
							label={t("chats") || "Chats"}
							onClick={onChatsClick}
							isCollapsed={isCollapsed}
							isActive={isAllChatsActive}
							tooltipContent={isCollapsed ? t("chats") || "Chats" : undefined}
						/>
					)}
					{/* Automations, Artifacts, Connectors and Playground are hidden in this
					    deployment: chat answers only from the indexed documents. */}
					{documentsItem && (
						<SidebarButton
							icon={documentsItem.icon}
							label={documentsItem.title}
							onClick={() => onNavItemClick?.(documentsItem)}
							isCollapsed={isCollapsed}
							isActive={documentsItem.isActive}
							tooltipContent={isCollapsed ? documentsItem.title : undefined}
						/>
					)}
				</div>

				{/* Chat sections - fills available space */}
				{isCollapsed ? (
					<div className="w-full" />
				) : (
					<div className="flex flex-col gap-1 pt-2 w-full min-h-0">
						<SidebarSection
							title={t("recents")}
							defaultOpen={true}
							fillHeight={true}
							alwaysShowAction={!disableTooltips && isAllChatsActive}
							action={
								onViewAllChats ? (
									<Button
										type="button"
										variant="ghost"
										onClick={onViewAllChats}
										className="h-auto cursor-pointer whitespace-nowrap bg-transparent p-0 text-xs font-medium text-muted-foreground/60 transition-colors hover:bg-transparent hover:text-muted-foreground"
									>
										{!disableTooltips && isAllChatsActive ? t("hide") : t("show_all")}
									</Button>
								) : undefined
							}
						>
							{isLoadingChats ? (
								<ChatListSkeletonRows />
							) : chats.length > 0 ? (
								<div className="relative">
									<div className={`flex flex-col gap-0.5 ${chats.length > 4 ? "pb-2" : ""}`}>
										{chats.slice(0, 14).map((chat) => (
											<ChatListItem
												key={chat.id}
												name={chat.name}
												isActive={chat.id === activeChatId}
												archived={chat.archived}
												dropdownOpen={openDropdownChatId === chat.id}
												onDropdownOpenChange={(open) =>
													setOpenDropdownChatId(open ? chat.id : null)
												}
												onClick={() => onChatSelect(chat)}
												onPrefetch={() => onChatPrefetch?.(chat)}
												onRename={() => onChatRename?.(chat)}
												onArchive={() => onChatArchive?.(chat)}
												onDelete={() => onChatDelete?.(chat)}
											/>
										))}
									</div>
									{/* Gradient fade indicator when more than 4 items */}
									{chats.length > 4 && (
										<div className="pointer-events-none absolute bottom-0 left-0 right-0 h-5 bg-gradient-to-t from-sidebar/80 to-transparent" />
									)}
								</div>
							) : (
								<p className="px-2 py-1 text-sm text-muted-foreground/60">{t("no_chats")}</p>
							)}
						</SidebarSection>
					</div>
				)}
			</div>

			{/* Footer */}
			<div className="mt-auto border-t">
				{/* Platform navigation */}
				{footerNavItems.length > 0 && (
					<NavSection
						items={footerNavItems}
						onItemClick={onNavItemClick}
						isCollapsed={isCollapsed}
					/>
				)}

				{!isCollapsed && (
					<div className="flex shrink-0 flex-col gap-0.5 py-1.5">
						<SidebarImportActions />
					</div>
				)}

				{renderUserProfile && (
					<SidebarUserProfile
						user={user}
						onUserSettings={onUserSettings}
						onAnnouncements={onAnnouncements}
						announcementUnreadCount={announcementUnreadCount}
						onLogout={onLogout}
						isCollapsed={isCollapsed}
						theme={theme}
						setTheme={setTheme}
					/>
				)}
			</div>
		</div>
	);
}

/** Desktop-only local folder action rendered above "Connect your agent". */
function SidebarImportActions() {
	const params = useParams();
	const workspaceId = getWorkspaceIdNumber(params) ?? 0;
	const { isDesktop } = usePlatform();
	const isAnonymous = useIsAnonymous();
	const { gate } = useLoginGate();
	const [folderWatchOpen, setFolderWatchOpen] = useState(false);
	const bumpWatchedFoldersRefresh = useSetAtom(watchedFoldersRefreshAtom);

	return (
		<>
			{isDesktop && (
				<SidebarButton
					icon={FolderSync}
					label="Watch Local Folder"
					onClick={() => (isAnonymous ? gate("watch local folders") : setFolderWatchOpen(true))}
				/>
			)}
			{isDesktop && !isAnonymous && (
				<FolderWatchDialog
					open={folderWatchOpen}
					onOpenChange={setFolderWatchOpen}
					workspaceId={workspaceId}
					onSuccess={() => bumpWatchedFoldersRefresh((c) => c + 1)}
				/>
			)}
		</>
	);
}
