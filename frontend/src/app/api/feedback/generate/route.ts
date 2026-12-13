import { proxyFeedback } from "@/lib/feedback-proxy";

export function POST(request: Request): Promise<Response> {
  return proxyFeedback(request, "generate");
}
