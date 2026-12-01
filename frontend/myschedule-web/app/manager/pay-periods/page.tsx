import type { Metadata } from "next";
import PayPeriodsPage from "@/components/manager/compliance/pay-periods-page";

export const metadata: Metadata = { title: "Pay periods" };

export default function Page() {
    return <PayPeriodsPage />;
}
