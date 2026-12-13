"use client";
import Link from "next/link";
import { Badge, Card, MaskBadge, PageHeader, Stepper } from "@/components/shared/ui";
import { STAGES, orderedImages, scriptStage, scriptStatus } from "@/lib/logic";
import { useStore } from "@/lib/store";

export default function ScriptsPage() {
  const { state } = useStore();
  return (
    <div className="space-y-6">
      <PageHeader
        title="Scripts"
        right={
          <div className="flex items-center gap-2.5">
            <Link
              href="/review"
              className="rounded-xl border border-border bg-white px-3.5 py-2 text-xs font-semibold text-secondary hover:bg-bg shadow-xs transition"
            >
              Review Queue →
            </Link>
            <Link href="/upload" className="rounded-xl bg-primary px-3.5 py-2 text-xs font-semibold text-deep hover:bg-primary-hover shadow-xs transition">
              Upload scripts
            </Link>
          </div>
        }
      />
      <div className="grid gap-5 md:grid-cols-2 2xl:grid-cols-3">
        {state.scripts.length === 0 ? (
          <div className="col-span-full rounded-2xl border border-dashed border-border bg-white p-12 text-center">
            <p className="text-sm font-semibold text-secondary">No student scripts uploaded yet</p>
            <p className="mt-1 text-xs text-muted">
              Upload handwritten exam script images to stage them for evaluation.
            </p>
            <Link
              href="/upload"
              className="mt-4 inline-flex items-center gap-2 rounded-xl bg-primary px-4 py-2 text-xs font-semibold text-deep hover:bg-primary-hover"
            >
              Upload scripts
            </Link>
          </div>
        ) : (
          state.scripts.map((s) => {
            const st = scriptStage(state, s);
            const status = scriptStatus(state, s);
            const imgs = orderedImages(s);
            const regions = state.regions.filter((r) => r.scriptId === s.id).length;
            return (
              <Link key={s.id} href={`/scripts/${s.id}`} className="group">
                <Card className="overflow-hidden transition group-hover:border-border group-hover:shadow-md">
                  <div className="flex gap-2 overflow-hidden bg-primary-tint px-4 pt-4">
                    {imgs.slice(0, 4).map((im) => (
                      <div key={im.id} className="relative w-24 shrink-0 overflow-hidden rounded-t border border-b-0 border-border bg-white">
                        {/* eslint-disable-next-line @next/next/no-img-element */}
                        <img src={im.originalUrl} alt="" className="h-28 w-full object-cover object-top" />
                        {im.maskStatus === "MASKED" && im.maskRect && (
                          <div
                            className="absolute bg-slate-900"
                            style={{
                              top: `${im.maskRect.y * 1.21}%`,
                              height: `${im.maskRect.height * 1.21}%`,
                              left: `${im.maskRect.x}%`,
                              width: `${im.maskRect.width}%`,
                            }}
                          />
                        )}
                        <span className="absolute bottom-1 right-1 rounded bg-white/90 px-1 text-[10px] font-semibold text-secondary">p{im.pageNumber}</span>
                      </div>
                    ))}
                  </div>
                  <div className="space-y-2.5 px-4 py-3.5">
                    <div className="flex items-center justify-between">
                      <span className="font-mono text-sm font-semibold">{s.pseudonymousCode}</span>
                      <Badge tone={status.tone}>{status.label}</Badge>
                    </div>
                    <Stepper steps={STAGES} current={st} />
                    <div className="flex items-center justify-between text-xs text-muted">
                      <span>{s.images.length} pages · {regions} regions</span>
                      <MaskBadge s={imgs[0]?.maskStatus ?? "PENDING"} />
                    </div>
                    <div className="pt-2 border-t border-border flex items-center justify-between text-xs font-semibold text-primary-text">
                      <span className="text-[11px] font-normal text-muted">Next action</span>
                      <span className="flex items-center gap-1 group-hover:translate-x-0.5 transition-transform">
                        {st === 0 ? "Order pages →" : st === 1 ? "Mask header →" : st === 2 ? "Map answers →" : "Review transcript →"}
                      </span>
                    </div>
                  </div>
                </Card>
              </Link>
            );
          })
        )}
      </div>
    </div>
  );
}
