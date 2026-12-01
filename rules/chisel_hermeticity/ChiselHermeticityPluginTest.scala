// Copyright 2026 Google LLC
//
// Licensed under the Apache License, Version 2.0 (the "License");
// you may not use this file except in compliance with the License.
// You may obtain a copy of the License at
//
//     http://www.apache.org/licenses/LICENSE-2.0
//
// Unless required by applicable law or agreed to in writing, software
// distributed under the License is distributed on an "AS IS" BASIS,
// WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
// See the License for the specific language governing permissions and
// limitations under the License.

package coralnpu.hermeticity

import java.nio.file.Files
import org.scalatest.freespec.AnyFreeSpec
import scala.reflect.internal.util.BatchSourceFile
import scala.tools.nsc.{Global, Settings}
import scala.tools.nsc.reporters.StoreReporter

class ChiselHermeticityPluginTest extends AnyFreeSpec {

  private def compileWithPlugin(code: String): List[String] = {
    val outDir   = Files.createTempDirectory("chisel_hermeticity_plugin_test_")
    val settings = new Settings()
    settings.usejavacp.value = true
    settings.outputDirs.setSingleOutput(outDir.toString)

    val reporter = new StoreReporter(settings)
    val compiler = new Global(settings, reporter) {
      override protected def loadRoughPluginsList() =
        List(new ChiselHermeticityPlugin(this))
    }

    val run = new compiler.Run()
    run.compileSources(List(new BatchSourceFile("Example.scala", code)))
    reporter.infos.toList
      .filter(_.severity == reporter.ERROR)
      .map(_.msg)
  }

  private def extractRules(errors: List[String]): List[String] = {
    val ruleRe = """\[chisel-hermeticity\] \[([a-z0-9-]+)\]""".r
    errors.flatMap(msg => ruleRe.findFirstMatchIn(msg).map(_.group(1)))
  }

  "ChiselHermeticityPlugin" - {
    "catches unordered Map and Set iteration, for-loops, and conversions" in {
      val errors = compileWithPlugin(
        """
        |object Demo {
        |  val m: Map[Int, Int] = Map(1 -> 10, 2 -> 20)
        |  val s: Set[Int] = Set(1, 2, 3)
        |  var acc = 0
        |  for ((k, v) <- m) { acc += k + v }
        |  val a = m.keys.map(_ + 1).toSeq
        |  val b = m.map { case (k, v) => (k + 1) -> v }.toSeq
        |  val c = s.reduce(_ + _)
        |  val d = s.toSeq
        |  val e = m.values.toList
        |}
        """.stripMargin
      )
      val rules = extractRules(errors)
      assert(rules.count(_ == "unordered-collection-op") >= 4, s"Got errors: $errors")
      assert(rules.count(_ == "unordered-collection-conversion") >= 2, s"Got errors: $errors")
    }

    "allows sorted conversions, ordered collections, and order-insensitive lookups" in {
      val errors = compileWithPlugin(
        """
        |import scala.collection.immutable.{ListMap, SeqMap, TreeMap, TreeSet}
        |import scala.collection.mutable
        |import scala.jdk.CollectionConverters._
        |
        |case class ParityBundle(par: Boolean)
        |
        |object Demo {
        |  val m: Map[Int, Int] = Map(1 -> 10, 2 -> 20)
        |  val s: Set[Int] = Set(1, 2, 3)
        |  val okLookup = m.getOrElse(1, 0) + (if (s.contains(2)) 1 else 0)
        |  val okKeys = m.keys.toSeq.sorted.map(_ + 1)
        |  val okEntries = m.toSeq.sortBy(_._1).map { case (k, v) => k + v }
        |  val okToSeqSorted = m.to(Seq).sortBy(_._1)
        |  val okSetToSeqSorted = s.to(Seq).sorted
        |  val okSet = Seq(1, 2, 3).toSet[Int].toSeq.sorted
        |  val okSetList = Seq(1, 2, 3).toSet[Int].toList.sortBy(x => -x)
        |  val okComment = m.keys.toSeq // Long comment that exceeds any fixed lookahead buffer length in regex linters
        |    .sorted
        |  val grouped = Seq(1, 2, 3, 4).groupBy(_ % 2)
        |  val okGrouped = grouped.toSeq.sortBy(_._1).map(_._2)
        |  val linked = mutable.LinkedHashMap[String, Int]("a" -> 1)
        |  linked.foreach { case (k, v) => val _ = (k, v) }
        |  val okLinkedKeys = linked.keySet.toSeq
        |  val okLinkedView = linked.view.map { case (k, v) => k -> (v + 1) }.toList
        |  val okLinkedMapValues = linked.view.mapValues(_ + 1).toSeq
        |  val seqMap: SeqMap[Int, Int] = ListMap(1 -> 2)
        |  val okSeqMap = seqMap.map { case (k, v) => k + v }.toSeq
        |  val okSeqMapKeySet = seqMap.keySet.toSeq
        |  val okSeqMapView = seqMap.view.toSeq
        |  val treeMap = TreeMap(1 -> 2)
        |  val okTreeMap = treeMap.values.toSeq
        |  val okTreeMapView = treeMap.view.mapValues(_ + 1).toSeq
        |  val treeSet = TreeSet(1, 2)
        |  val okTreeSet = treeSet.toSeq
        |  val okJavaLinked = new java.util.LinkedHashMap[Int, Int]().asScala.toSeq
        |  val okFlatMapToSet = Seq(m).flatMap(_.values).toSet
        |  val okParityField = ParityBundle(true).par
        |  def lookupParam(mm: mutable.Map[String, Int]): Int = mm("k")
        |}
        """.stripMargin
      )
      assert(errors.isEmpty, s"Expected no errors, got: $errors")
    }

    "catches unordered groupBy consumed without sorting" in {
      val errors = compileWithPlugin(
        """
        |object Demo {
        |  val grouped = Seq(1, 2, 3, 4).groupBy(_ % 2)
        |  for ((k, vs) <- grouped) {
        |    val _ = (k, vs)
        |  }
        |}
        """.stripMargin
      )
      assert(extractRules(errors) == List("unordered-collection-op"), s"Got errors: $errors")
    }

    "catches unordered flatMap even when chained with toMap, toSet, or sorted" in {
      val errors = compileWithPlugin(
        """
        |object Demo {
        |  val m = Map(1 -> 2, 3 -> 4)
        |  val s = Set(1, 2, 3)
        |  val a = m.flatMap { case (k, v) => Some(k -> v) }.toMap
        |  val b = m.flatMap { case (k, _) => Seq(k) }.toSet
        |  val c = s.flatMap(x => Seq(x + 1)).toSet
        |}
        """.stripMargin
      )
      assert(
        extractRules(errors) == List(
          "unordered-collection-op",
          "unordered-collection-op",
          "unordered-collection-op"
        ),
        s"Got errors: $errors"
      )
    }

    "catches flatMap returning unordered Map view across lambda, block, match, and if forms" in {
      val errors = compileWithPlugin(
        """
        |object Demo {
        |  val ms = Seq(Map("a" -> 1, "b" -> 2))
        |  val flag = true
        |  val b1: Seq[Int] = ms.flatMap(_.values)
        |  val b2: Seq[Int] = ms.flatMap { m => val x = 1; val _ = x; m.values }
        |  val b3: Seq[Int] = ms.flatMap { case m => m.values }
        |  val b4: Seq[Int] = ms.flatMap(m => if (flag) m.values else Nil)
        |}
        """.stripMargin
      )
      assert(
        extractRules(errors) == List.fill(4)("unordered-flatmap-result"),
        s"Got errors: $errors"
      )
    }

    "catches unordered view.mapValues and unordered java.util.HashMap.asScala" in {
      val errors = compileWithPlugin(
        """
        |import scala.jdk.CollectionConverters._
        |
        |object Demo {
        |  val m = Map(1 -> 2, 3 -> 4)
        |  val a = m.view.mapValues(_ + 1).toSeq
        |  val jm: java.util.Map[Int, Int] = java.util.Collections.singletonMap(1, 2)
        |  val b = jm.asScala.toSeq
        |}
        """.stripMargin
      )
      assert(
        extractRules(errors) == List(
          "unordered-collection-conversion",
          "unordered-collection-conversion"
        ),
        s"Got errors: $errors"
      )
    }

    "catches unordered mutable collection factories and constructors including .empty" in {
      val errors = compileWithPlugin(
        """
        |import scala.collection.mutable
        |import java.util.{HashMap => JHashMap, HashSet => JHashSet, IdentityHashMap}
        |
        |object Demo {
        |  val m1 = mutable.Map[String, Int]()
        |  val m2 = mutable.Map.empty[String, Int]
        |  val m3 = new mutable.HashMap[String, Int]()
        |  val s1 = mutable.Set[Int]()
        |  val s2 = mutable.HashSet.empty[Int]
        |  val j1 = new JHashMap[String, Int]()
        |  val j2 = new JHashSet[String]()
        |  val j3 = new IdentityHashMap[String, Int]()
        |}
        """.stripMargin
      )
      val rules = extractRules(errors)
      assert(rules.size == 8 && rules.forall(_ == "unordered-mutable-collection"), s"Got: $errors")
    }

    "catches every nondeterministic API, default-charset IO, and 1980-01-01 ZIP sentinel" in {
      val errors = compileWithPlugin(
        """
        |import java.io.{File, FileReader, FileWriter, PrintWriter}
        |import java.time.{Instant, LocalDateTime}
        |import java.util.{Date, UUID}
        |import scala.sys.env
        |
        |object Demo {
        |  val r1 = scala.util.Random.nextInt()
        |  val r2 = new java.util.Random()
        |  val r3 = Math.random()
        |  val r4 = scala.math.random()
        |  val r5 = UUID.randomUUID()
        |  val t1 = System.currentTimeMillis()
        |  val t2 = System.nanoTime()
        |  val t3 = Instant.now()
        |  val t4 = new Date()
        |  val e1 = sys.env("HOME")
        |  val e2 = env("HOME")
        |  val e3 = System.getenv("HOME")
        |  val fs = new File(".").listFiles()
        |  val ih = System.identityHashCode(this)
        |  val pw = new PrintWriter("/tmp/x")
        |  val fw = new FileWriter("/tmp/x")
        |  val fr = new FileReader("/tmp/x")
        |  val bs = "abc".getBytes()
        |  val dt = LocalDateTime.of(1980, 1, 1, 0, 0, 0)
        |}
        """.stripMargin
      )
      val counts = extractRules(errors).groupBy(identity).view.mapValues(_.size).toMap
      assert(
        counts == Map(
          "nondeterministic-random"   -> 5,
          "nondeterministic-time"     -> 4,
          "ambient-env-or-fs"         -> 4,
          "identity-hash"             -> 1,
          "default-charset-io"        -> 4,
          "zip-dostime-1980-sentinel" -> 1
        ),
        s"Got counts=$counts errors=$errors"
      )
    }

    "allows explicit UTF-8 IO, safe ZIP timestamp, char literals, comments, and suppressions" in {
      val unsuppressed = compileWithPlugin(
        """
        |object Demo {
        |  val e = sys.env("FOO")
        |}
        """.stripMargin
      )
      assert(extractRules(unsuppressed) == List("ambient-env-or-fs"), s"Got: $unsuppressed")

      val errors = compileWithPlugin(
        """
        |import java.io.{PrintWriter, StringWriter}
        |import java.nio.charset.StandardCharsets
        |import java.time.LocalDateTime
        |
        |object Demo {
        |  // m.keys.map(_ + 1) System.currentTimeMillis()
        |  val quote = '"'
        |  val doc = "new PrintWriter(x) LocalDateTime.of(1980, 1, 1, 0, 0, 0)"
        |  val pw1 = new PrintWriter("/tmp/x", StandardCharsets.UTF_8.name())
        |  val pw2 = new PrintWriter(new StringWriter())
        |  val bs = "abc".getBytes(StandardCharsets.UTF_8)
        |  val dt = LocalDateTime.of(1980, 1, 2, 0, 0, 0)
        |  val allowedSameLine = sys.env("FOO") // chisel-hermeticity: allow
        |  // chisel-hermeticity: allow
        |  val allowedPrevLine = scala.math.random()
        |  @SuppressWarnings(Array("chisel-hermeticity"))
        |  def allowedByAnnotation(): Long = System.currentTimeMillis()
        |}
        """.stripMargin
      )
      assert(errors.isEmpty, s"Expected no errors, got: $errors")
    }

    "does not let char literals hide subsequent violations" in {
      val errors = compileWithPlugin(
        """
        |object Demo {
        |  val quote = '"'
        |  val m = Map(1 -> 2)
        |  val bad = m.keys.map(_ + 1).toSeq
        |  val done = "done"
        |}
        """.stripMargin
      )
      assert(extractRules(errors).contains("unordered-collection-op"), s"Got errors: $errors")
    }
  }
}
