"use client";

import { AdminDashboard } from "@/components/admin/AdminDashboard";
import { StudentDashboard } from "@/components/student/StudentDashboard";
import { TeacherDashboard } from "@/components/teacher/TeacherDashboard";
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
