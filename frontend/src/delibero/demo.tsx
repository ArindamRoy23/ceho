import { Reader } from "./reader";
import { sample } from "./sample";

export function DemoPage() {
  return <Reader service={sample} demo />;
}
