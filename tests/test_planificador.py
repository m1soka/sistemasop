"""Pruebas de integración del ejecutable con planes aislados y procesos reales."""

import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
BINARY = ROOT / "planificador"
START = re.compile(r"^\[HIJO\] Tarea '([^']+)' iniciada")
FINISH = re.compile(r"^\[PADRE\] Mensaje recibido por IPC: La tarea '([^']+)' termino")
INPUTS = re.compile(r"^\[HIJO\] Tarea '([^']+)' recibio insumos: (.*)")


class PlanificadorTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.plan = Path(directory.name) / "plan.txt"

    def execute(self, k, probability=0):
        return subprocess.run(
            [BINARY, self.plan, str(k)], text=True, capture_output=True, timeout=20,
            env={**os.environ, "PROB_FALLO": str(probability)},
        )

    def simulate(self, k, probability=0):
        result = self.execute(k, probability)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--- SIMULACION FINALIZADA ---", result.stdout)
        return result

    def check_trace(self, output, dependencies, k):
        """Reconstruye las tareas iniciadas y aún no recogidas a partir de la salida."""
        active, done = set(), set()
        for line in output.splitlines():
            if match := START.match(line):
                name = match[1]
                self.assertIn(name, dependencies)
                self.assertNotIn(name, active | done)
                self.assertLessEqual(dependencies[name], done, name)
                active.add(name)
                self.assertLessEqual(len(active), k)
            elif match := FINISH.match(line):
                name = match[1]
                self.assertIn(name, active)
                active.remove(name)
                done.add(name)
        self.assertFalse(active)
        self.assertEqual(done, set(dependencies))

    def test_example(self):
        self.plan = ROOT / "tests" / "plan.txt"
        dependencies = {
            "prender_carbon": set(), "comprar_carne": set(), "comprar_pan": set(),
            "asar_longaniza": {"prender_carbon", "comprar_carne"},
            "armar_choripan": {"comprar_pan", "asar_longaniza"},
            "servir_mesa": {"armar_choripan"}, "brindar": {"servir_mesa"},
        }
        self.check_trace(self.simulate(3).stdout, dependencies, 3)

    def test_diamond_delivers_each_input_once(self):
        self.plan.write_text("D:union:0:[B, C, B]\nB:izq:1:A\nC:der:1:A\nA:raiz:0:\n")
        out = self.simulate(2).stdout
        self.check_trace(out, {
            "raiz": set(), "izq": {"raiz"}, "der": {"raiz"}, "union": {"izq", "der"}
        }, 2)
        inputs = [match[2] for line in out.splitlines()
                  if (match := INPUTS.match(line)) and match[1] == "union"]
        self.assertEqual(len(inputs), 1)
        self.assertCountEqual(re.findall(r"La tarea '([^']+)'", inputs[0]), ["izq", "der"])

    def test_seeded_dag_respects_limit_and_all_edges(self):
        subprocess.run([sys.executable, ROOT / "gen_plan.py", "40", "42", self.plan],
                       check=True, timeout=5, capture_output=True)
        graph = {}
        for line in self.plan.read_text().splitlines():
            _, name, _, edges = (field.strip() for field in line.split(":"))
            graph[name] = {"tarea_" + x for x in re.findall(r"\d+", edges)}
        self.assertEqual(len(graph), 40)
        for k in (1, 2, 5):
            with self.subTest(k=k):
                self.check_trace(self.simulate(k).stdout, graph, k)

    def test_cycles_only_block_affected_nodes(self):
        self.plan.write_text("A:a:0:B\nB:b:0:A\nC:c:0:C\nD:d:0:C\nE:libre:0:\n")
        result = self.simulate(2)
        self.assertIn("ciclos", result.stderr)
        self.assertIn("4 tareas no se ejecutaron", result.stdout)
        self.check_trace(result.stdout, {"libre": set()}, 2)

    def test_missing_dependency_does_not_release_descendants(self):
        self.plan.write_text("A:a:0:X,B\nB:b:0:\nC:c:0:A\n")
        result = self.simulate(2)
        self.assertIn("no existe", result.stderr)
        self.assertNotIn("ciclos", result.stderr)
        self.check_trace(result.stdout, {"b": set()}, 2)

    def test_internal_failure_propagates(self):
        self.plan.write_text("A:a:0:\nB:b:0:A\nC:c:0:B\n")
        out = self.simulate(3, probability=100).stdout
        self.assertIn("'a' FALLO INTERNAMENTE", out)
        self.assertEqual(out.count("iniciada"), 1)
        self.assertIn("2 tareas no se ejecutaron", out)

    @unittest.skipUnless(sys.platform == "linux" and hasattr(os, "pidfd_open")
                         and hasattr(signal, "pidfd_send_signal"), "requiere pidfd en Linux")
    def test_two_concurrent_children_fail_but_independent_branch_finishes(self):
        # Las dos primeras raíces ocupan ambos cupos hasta que el test las interrumpe.
        self.plan.write_text("A:a:30000:\nB:b:30000:\nC:c:0:\nD:d:0:A,C\nE:e:0:D\nF:f:0:C\nG:g:0:B\n")
        trace = self.plan.with_suffix(".log")
        with trace.open("w") as output, subprocess.Popen(
            [BINARY, self.plan, "2"], stdout=output, start_new_session=True,
            env={**os.environ, "PROB_FALLO": "0"},
        ) as parent:
            try:
                deadline = time.monotonic() + 5
                while trace.read_text().count("iniciada") < 2:
                    self.assertIsNone(parent.poll())
                    self.assertLess(time.monotonic(), deadline, "No se ocuparon los dos cupos")
                    time.sleep(0.01)
                # Tomar una única instantánea antes de liberar cupos. Nunca señalar
                # a los hijos que el padre lance posteriormente.
                pids = subprocess.check_output(
                    ["ps", "--ppid", str(parent.pid), "-o", "pid="], text=True, timeout=3
                ).split()
                self.assertEqual(len(pids), 2)
                for pid in pids:
                    fd = os.pidfd_open(int(pid))
                    try:
                        signal.pidfd_send_signal(fd, signal.SIGTERM)
                    finally:
                        os.close(fd)
                self.assertEqual(parent.wait(timeout=5), 0)
            finally:
                if parent.poll() is None:
                    os.killpg(parent.pid, signal.SIGKILL)
        out = trace.read_text()
        self.assertCountEqual(re.findall(r"La tarea '([^']+)' reporto un error", out), ["a", "b"])
        self.assertEqual(re.findall(r"IPC: La tarea '([^']+)'", out), ["c", "f"])
        self.assertEqual(out.count("iniciada"), 4)
        self.assertIn("3 tareas no se ejecutaron", out)

    def test_invalid_cli_does_not_launch_tasks(self):
        self.plan.write_text("A:a:0:\n")
        invalid = ["", "-1", "+2", " 2", "2x", "1.0", "9" * 80]
        for k, probability in ([(v, 0) for v in invalid + ["0"]] +
                               [(1, v) for v in invalid + ["101"]]):
            with self.subTest(k=k, probability=probability):
                result = self.execute(k, probability)
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn("[HIJO]", result.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
