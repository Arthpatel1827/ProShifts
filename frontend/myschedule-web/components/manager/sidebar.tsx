"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import {
    LogOut,
    ShieldCheck,
    Wallet,
    PanelLeftClose,
    PanelLeftOpen,
    LayoutDashboard,
    Calendar,
    Users,
    BarChart3,
    ListChecks,
    MessageSquare,
    Settings,
    Clock,
} from "lucide-react";
import { cn } from "@/lib/utils";
import { useManager } from "./manager-context";
import { Avatar } from "@/components/ui/primitives";
import { logout } from "@/lib/api/auth";
import { useSidebarCollapsed } from "@/lib/hooks/use-sidebar-collapsed";

const NAV_ITEMS = [
    { href: "/manager/dashboard", label: "Dashboard", icon: LayoutDashboard },
    { href: "/manager/schedule", label: "Schedule", icon: Calendar },
    { href: "/manager/timesheets", label: "Timesheets", icon: Clock },
    { href: "/manager/pay-periods", label: "Pay periods", icon: Wallet },
    { href: "/manager/compliance", label: "Compliance", icon: ShieldCheck },
    { href: "/manager/team", label: "Team", icon: Users },
    { href: "/manager/analytics", label: "Analytics", icon: BarChart3 },
    { href: "/manager/requests", label: "Requests", icon: ListChecks, badge: "pending" as const },
    { href: "/manager/messaging", label: "Messaging", icon: MessageSquare },
    { href: "/manager/settings", label: "Settings", icon: Settings },
];

export function Sidebar({ open, onNavigate }: { open: boolean; onNavigate: () => void }) {
    const pathname = usePathname();
    const router = useRouter();
    const { pending, user } = useManager();
    // Collapsed to icons on desktop; the phone-size drawer always shows labels.
    const [collapsedPref, toggleCollapsed] = useSidebarCollapsed();
    const collapsed = collapsedPref && !open;
    const name = user?.display_name || user?.username || "";

    async function handleLogout() {
        await logout();
        router.push("/login");
    }

    return (
        <>
            {/* Mobile scrim */}
            <div
                onClick={onNavigate}
                aria-hidden
                className={cn(
                    "fixed inset-0 z-30 bg-black/30 transition-opacity lg:hidden",
                    open ? "opacity-100" : "pointer-events-none opacity-0"
                )}
            />
            <aside
                className={cn(
                    "fixed inset-y-0 left-0 z-40 flex w-60 flex-col border-r border-border bg-sidebar transition-[transform,width] duration-200 lg:static lg:translate-x-0",
                    open ? "translate-x-0" : "-translate-x-full",
                    collapsed && "lg:w-16"
                )}
            >
                <div className={cn("flex h-16 shrink-0 items-center gap-2", collapsed ? "justify-center px-2" : "px-5")}>
                    {!collapsed && (
                        <>
                            <span className="flex size-7 items-center justify-center rounded-lg bg-primary text-sm font-bold text-primary-foreground">
                                P
                            </span>
                            <span className="flex-1 text-lg font-semibold text-foreground">ProShifts</span>
                        </>
                    )}
                    <button
                        onClick={toggleCollapsed}
                        className="hidden rounded-md p-1.5 text-muted-foreground transition-colors hover:bg-accent hover:text-foreground lg:block"
                        aria-label={collapsed ? "Expand sidebar" : "Collapse sidebar"}
                        title={collapsed ? "Expand sidebar" : "Collapse sidebar"}
                    >
                        {collapsed ? <PanelLeftOpen className="size-4" /> : <PanelLeftClose className="size-4" />}
                    </button>
                </div>

                <nav className={cn("flex-1 space-y-1 overflow-y-auto py-4", collapsed ? "px-2" : "px-3")} aria-label="Manager navigation">
                    {NAV_ITEMS.map((item) => {
                        const isActive = pathname.startsWith(item.href);
                        const Icon = item.icon;
                        const count = item.badge === "pending" ? pending?.total ?? 0 : 0;
                        return (
                            <Link
                                key={item.href}
                                href={item.href}
                                onClick={onNavigate}
                                aria-current={isActive ? "page" : undefined}
                                title={collapsed ? item.label : undefined}
                                aria-label={collapsed ? item.label : undefined}
                                className={cn(
                                    "relative flex items-center gap-3 rounded-md py-2 text-sm font-medium transition-colors",
                                    collapsed ? "justify-center px-2" : "px-3",
                                    isActive
                                        ? "bg-primary text-primary-foreground"
                                        : "text-muted-foreground hover:bg-accent hover:text-accent-foreground"
                                )}
                            >
                                <Icon className="h-4 w-4 shrink-0" />
                                {!collapsed && <span className="flex-1">{item.label}</span>}
                                {count > 0 && collapsed && (
                                    <span className="absolute right-1 top-1 size-2 rounded-full bg-destructive" aria-label={`${count} pending`} />
                                )}
                                {count > 0 && !collapsed && (
                                    <span
                                        className={cn(
                                            "min-w-5 rounded-full px-1.5 py-0.5 text-center text-[11px] font-semibold tabular-nums",
                                            isActive ? "bg-primary-foreground/20" : "bg-primary text-primary-foreground"
                                        )}
                                        aria-label={`${count} pending`}
                                    >
                                        {count > 99 ? "99+" : count}
                                    </span>
                                )}
                            </Link>
                        );
                    })}
                </nav>

                <div className={cn("shrink-0 border-t border-border py-3", collapsed ? "px-2" : "px-3")}>
                    {name && !collapsed && (
                        <div className="mb-2 flex items-center gap-2.5 px-2">
                            <Avatar name={name} />
                            <div className="min-w-0 leading-tight">
                                <p className="truncate text-sm font-medium text-foreground">{name}</p>
                                <p className="truncate text-xs capitalize text-muted-foreground">{user?.role}</p>
                            </div>
                        </div>
                    )}
                    <button
                        onClick={handleLogout}
                        title={collapsed ? "Sign out" : undefined}
                        aria-label={collapsed ? "Sign out" : undefined}
                        className={cn(
                            "flex w-full items-center gap-3 rounded-md py-2 text-sm font-medium text-muted-foreground transition-colors hover:bg-destructive/10 hover:text-destructive",
                            collapsed ? "justify-center px-2" : "px-3"
                        )}
                    >
                        <LogOut className="h-4 w-4 shrink-0" />
                        {!collapsed && "Sign out"}
                    </button>
                </div>
            </aside>
        </>
    );
}
