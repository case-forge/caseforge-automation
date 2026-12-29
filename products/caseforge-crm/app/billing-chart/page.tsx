import { PageTopBar } from "@/components/PageTopBar";
import { BillingChart } from "@/components/BillingChart";

export const metadata = { title: "Billing by Day" };

export default function BillingChartPage() {
  return (
    <main className="page-shell billing-chart-page">
      <PageTopBar />
      <BillingChart />
    </main>
  );
}
