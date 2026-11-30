"use client";

import { AdminDashboard } from "@/components/AdminDashboard";
import { StudentDashboard } from "@/components/StudentDashboard";
import { TeacherDashboard } from "@/components/TeacherDashboard";
import { useStore } from "@/lib/store";

export default function HomePage() {
  const { user } = useStore();

  if (user?.role === "ADMIN") {
    return <AdminDashboard />;
  }
  if (user?.role === "STUDENT") {
    return <StudentDashboard />;
  }
  return <TeacherDashboard />;
}
