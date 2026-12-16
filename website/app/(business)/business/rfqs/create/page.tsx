"use client";

import { BusinessPageHeader } from "../../../../components/business/business-page-header";
import { CreateRfqForm } from "../../../../components/business/create-rfq-form";
import { Button } from "../../../../components/ui/button";

export default function CreateRecurringRfqPage() {
  return (
    <div className="space-y-6">
      <BusinessPageHeader
        title="Create RFQ"
        description="Create a procurement request and invite farmers to submit offers."
        eyebrow="B2B procurement"
      >
        <Button variant="outline" onClick={() => window.location.assign("/business/rfqs")}>
          Back to My RFQs
        </Button>
      </BusinessPageHeader>

      <CreateRfqForm
        initialRecurring
        onDone={() => window.location.assign("/business/rfqs")}
      />
    </div>
  );
}
