import type { Metadata } from 'next';
import './globals.css';
import { brandIcon } from '../lib/brand';
export const metadata: Metadata = { title: 'AI Market Monitor', description: '美股 AI 产业链行情看板', icons: { icon: { url: brandIcon, type: 'image/svg+xml' } } };
export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) { return <html lang="zh-CN"><body>{children}</body></html>; }
