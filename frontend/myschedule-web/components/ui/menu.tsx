"use client";

// A small dropdown menu (Base UI Menu) styled like the rest of the app.
import { Menu as MenuPrimitive } from "@base-ui/react/menu";
import type { LucideIcon } from "lucide-react";
import { cn } from "@/lib/utils";

export type MenuEntry = {
    label: string;
    icon?: LucideIcon;
    hint?: string;
    onSelect: () => void;
    disabled?: boolean;
    separatorBefore?: boolean;
};

export function DropdownMenu({
    trigger, items, align = "end", label,
}: {
    /** The button that opens the menu (rendered as the trigger). */
    trigger: React.ReactElement;
    items: MenuEntry[];
    align?: "start" | "end";
    label?: string;
}) {
    return (
        <MenuPrimitive.Root>
            <MenuPrimitive.Trigger render={trigger} aria-label={label} />
            <MenuPrimitive.Portal>
                <MenuPrimitive.Positioner align={align} sideOffset={6} className="z-50 outline-none">
                    <MenuPrimitive.Popup className="min-w-56 rounded-lg border border-border bg-popover p-1 text-popover-foreground shadow-lg outline-none transition-opacity data-[ending-style]:opacity-0 data-[starting-style]:opacity-0">
                        {items.map((item) => {
                            const Icon = item.icon;
                            return (
                                <div key={item.label}>
                                    {item.separatorBefore && <MenuPrimitive.Separator className="my-1 h-px bg-border" />}
                                    <MenuPrimitive.Item
                                        onClick={item.onSelect}
                                        disabled={item.disabled}
                                        className={cn(
                                            "flex cursor-default items-start gap-2.5 rounded-md px-2.5 py-2 text-sm outline-none select-none",
                                            "data-[highlighted]:bg-muted data-[disabled]:opacity-50"
                                        )}
                                    >
                                        {Icon && <Icon className="mt-0.5 size-4 shrink-0 text-muted-foreground" />}
                                        <span className="min-w-0">
                                            <span className="block font-medium">{item.label}</span>
                                            {item.hint && <span className="block text-xs text-muted-foreground">{item.hint}</span>}
                                        </span>
                                    </MenuPrimitive.Item>
                                </div>
                            );
                        })}
                    </MenuPrimitive.Popup>
                </MenuPrimitive.Positioner>
            </MenuPrimitive.Portal>
        </MenuPrimitive.Root>
    );
}
