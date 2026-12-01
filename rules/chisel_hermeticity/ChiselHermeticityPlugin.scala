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

import scala.tools.nsc.{Global, Phase}
import scala.tools.nsc.plugins.{Plugin, PluginComponent}

/** Scalac compiler plugin that enforces Chisel RTL hermeticity on typed Scala ASTs.
  *
  * Runs immediately after `typer` so every check uses resolved Scala/JVM types and symbols rather
  * than fragile source-text regexes. Suppress an intentional exception with either
  * `@SuppressWarnings(Array("chisel-hermeticity"))` or a `// chisel-hermeticity: allow` comment on
  * the same or preceding line.
  */
class ChiselHermeticityPlugin(val global: Global) extends Plugin {
  val name: String        = "chisel-hermeticity"
  val description: String =
    "Checks Chisel RTL sources for nondeterministic collections, APIs, charset defaults, and ZIP timestamps."

  private var warnOnly: Boolean = false

  override def init(options: List[String], error: String => Unit): Boolean = {
    options.foreach {
      case "warn-only" => warnOnly = true
      case other       => error(s"Unknown option for $name: $other")
    }
    true
  }

  override val optionsHelp: Option[String] = Some(
    "  -P:chisel-hermeticity:warn-only    Report findings as warnings instead of errors."
  )

  val components: List[PluginComponent] = List(new HermeticityComponent(global, () => warnOnly))
}

private class HermeticityComponent(val global: Global, isWarnOnly: () => Boolean)
    extends PluginComponent {
  import global._

  val phaseName: String                 = "chisel-hermeticity"
  val runsAfter: List[String]           = List("typer")
  override val runsBefore: List[String] = List("patmat")

  private val AllowCommentMarker = "chisel-hermeticity: allow"
  private val SuppressKey        = "chisel-hermeticity"

  private val OrderedCollectionClasses: Set[String] = Set(
    "scala.collection.SeqMap",
    "scala.collection.SortedMap",
    "scala.collection.SortedSet",
    "scala.collection.immutable.ListMap",
    "scala.collection.immutable.VectorMap",
    "scala.collection.immutable.TreeSeqMap",
    "scala.collection.immutable.TreeMap",
    "scala.collection.immutable.TreeSet",
    "scala.collection.mutable.LinkedHashMap",
    "scala.collection.mutable.LinkedHashSet",
    "scala.collection.mutable.ListMap",
    "scala.collection.mutable.TreeMap",
    "scala.collection.mutable.TreeSet",
    "java.util.LinkedHashMap",
    "java.util.LinkedHashSet",
    "java.util.SortedMap",
    "java.util.SortedSet",
    "java.util.TreeMap",
    "java.util.TreeSet"
  )

  private val UnorderedCollectionBaseClasses: Set[String] = Set(
    "scala.collection.Map",
    "scala.collection.MapOps",
    "scala.collection.Set",
    "scala.collection.SetOps",
    "java.util.Map",
    "java.util.Set"
  )

  private val UnorderedProjectionMethods: Set[String] = Set(
    "keys",
    "values",
    "keySet",
    "entrySet",
    "view",
    "filter",
    "filterNot",
    "withFilter",
    "mapValues",
    "filterKeys",
    "asScala",
    "asJava"
  )

  private val OrderSensitiveMethods: Set[String] = Set(
    "foreach",
    "map",
    "flatMap",
    "collect",
    "scan",
    "scanLeft",
    "scanRight",
    "fold",
    "foldLeft",
    "foldRight",
    "reduce",
    "reduceLeft",
    "reduceRight",
    "reduceOption",
    "reduceLeftOption",
    "reduceRightOption",
    "mkString",
    "addString",
    "zip",
    "zipWithIndex",
    "zipAll",
    "sliding",
    "grouped",
    "partition",
    "span",
    "takeWhile",
    "dropWhile",
    "take",
    "drop",
    "slice",
    "head",
    "headOption",
    "last",
    "lastOption",
    "tail",
    "init",
    "find"
  )

  private val UnsortedSeqConversions: Set[String] = Set(
    "toSeq",
    "toList",
    "toVector",
    "toArray",
    "toIndexedSeq",
    "toBuffer",
    "iterator",
    "keysIterator",
    "valuesIterator"
  )

  private val SortOrUnorderedSinkMethods: Set[String] = Set(
    "sorted",
    "sortBy",
    "sortWith",
    "toSet",
    "toMap"
  )

  private val UnorderedMutableConstructors: Set[String] = Set(
    "scala.collection.mutable.Map",
    "scala.collection.mutable.HashMap",
    "scala.collection.mutable.Set",
    "scala.collection.mutable.HashSet",
    "java.util.HashMap",
    "java.util.HashSet",
    "java.util.IdentityHashMap"
  )

  private val UnorderedMutableFactoryMethods: Set[String] = Set(
    "apply",
    "empty",
    "from",
    "newBuilder",
    "fill",
    "tabulate"
  )

  private val RandomClassesOrModules: Set[String] = Set(
    "scala.util.Random",
    "java.util.Random",
    "java.security.SecureRandom",
    "java.util.concurrent.ThreadLocalRandom"
  )

  private val RandomMethods: Set[String] = Set(
    "java.lang.Math.random",
    "scala.math.random",
    "java.util.UUID.randomUUID"
  )

  private val NondeterministicTimeMethods: Set[String] = Set(
    "java.lang.System.currentTimeMillis",
    "java.lang.System.nanoTime",
    "java.time.Instant.now",
    "java.time.LocalDateTime.now",
    "java.time.LocalDate.now",
    "java.time.LocalTime.now",
    "java.time.ZonedDateTime.now",
    "java.time.OffsetDateTime.now",
    "java.time.OffsetTime.now",
    "java.time.Clock.systemDefaultZone",
    "java.time.Clock.systemUTC",
    "java.time.Clock.system"
  )

  private val AmbientEnvOrFsMethods: Set[String] = Set(
    "scala.sys.env",
    "java.lang.System.getenv",
    "java.io.File.listFiles",
    "java.io.File.list",
    "java.nio.file.Files.list",
    "java.nio.file.Files.walk"
  )

  def newPhase(prev: Phase): Phase = new StdPhase(prev) {
    def apply(unit: CompilationUnit): Unit = {
      new HermeticityTraverser(unit).traverse(unit.body)
    }
  }

  private class HermeticityTraverser(unit: CompilationUnit) extends Traverser {
    private var suppressed: Boolean = false
    // AST subtrees whose outer node immediately sorts or discards order (e.g. `.toSeq.sorted`).
    private val exemptSubtrees = new java.util.IdentityHashMap[Tree, java.lang.Boolean]()

    private def report(pos: Position, rule: String, msg: String): Unit = {
      if (suppressed || hasAllowComment(pos)) return
      val formatted = s"[chisel-hermeticity] [$rule] $msg"
      if (isWarnOnly()) {
        reporter.warning(pos, formatted)
      } else {
        reporter.error(pos, formatted)
      }
    }

    private def hasAllowComment(pos: Position): Boolean = {
      if (pos == null || !pos.isDefined) return false
      val src                                            = pos.source
      val line                                           = pos.line // 1-based
      def lineContainsMarker(oneBasedLine: Int): Boolean = {
        if (oneBasedLine < 1 || oneBasedLine > src.length) return false
        try {
          val text = src.lineToString(oneBasedLine - 1)
          text.contains(AllowCommentMarker)
        } catch {
          case _: IndexOutOfBoundsException => false
        }
      }
      lineContainsMarker(line) || lineContainsMarker(line - 1)
    }

    private def hasSuppressAnnotation(sym: Symbol): Boolean = {
      if (sym == null || sym == NoSymbol) return false
      sym.annotations.exists(isSuppressHermeticityAnnotation)
    }

    private def classfileArgContainsSuppress(arg: ClassfileAnnotArg): Boolean = arg match {
      case LiteralAnnotArg(Constant(s: String)) => s == SuppressKey || s == "all"
      case ArrayAnnotArg(args)                  => args.exists(classfileArgContainsSuppress)
      case NestedAnnotArg(annInfo)              => isSuppressHermeticityAnnotation(annInfo)
      case _                                    => false
    }

    private def isSuppressHermeticityAnnotation(ann: AnnotationInfo): Boolean = {
      if (ann.tree.tpe == null) return false
      val annName = ann.tree.tpe.typeSymbol.fullName
      if (annName != "java.lang.SuppressWarnings") return false
      val inTreeArgs = ann.args.exists { arg =>
        arg.exists {
          case Literal(Constant(s: String)) => s == SuppressKey || s == "all"
          case _                            => false
        }
      }
      val inAssocs = ann.assocs.exists { case (_, arg) => classfileArgContainsSuppress(arg) }
      inTreeArgs || inAssocs
    }

    private def withSuppression(extraSuppressed: Boolean)(body: => Unit): Unit = {
      val prev = suppressed
      if (extraSuppressed) suppressed = true
      try {
        body
      } finally {
        suppressed = prev
      }
    }

    private def fullNameOf(sym: Symbol): String = {
      if (sym == null || sym == NoSymbol) "" else sym.fullName
    }

    private def hasOrderedType(tpe: Type): Boolean = {
      if (tpe == null || tpe == NoType) return false
      val widened = tpe.widen.dealias
      widened.baseClasses.exists(bc => OrderedCollectionClasses.contains(bc.fullName))
    }

    private def hasUnorderedBaseType(tpe: Type): Boolean = {
      if (tpe == null || tpe == NoType) return false
      val widened = tpe.widen.dealias
      if (hasOrderedType(widened)) return false
      widened.baseClasses.exists(bc => UnorderedCollectionBaseClasses.contains(bc.fullName))
    }

    private def unwrapCollectionConverter(tree: Tree): Tree = tree match {
      case Apply(fun, List(arg))
          if fullNameOf(fun.symbol).startsWith("scala.jdk.CollectionConverters.") ||
            fullNameOf(fun.symbol).startsWith("scala.collection.convert.") =>
        arg
      case _ => tree
    }

    /** Returns true if `tree` evaluates to an unordered Map, Set, or view/projection of one. */
    private def isUnorderedCollection(tree: Tree): Boolean = {
      if (tree == null) return false
      if (hasOrderedType(tree.tpe)) return false
      unwrapCall(tree) match {
        case Some((rawQual, methodName)) if UnorderedProjectionMethods.contains(methodName) =>
          val qual = unwrapCollectionConverter(rawQual)
          if (
            hasOrderedType(qual.tpe) || hasUnorderedBaseType(qual.tpe) ||
            isUnorderedCollection(qual)
          ) {
            return isUnorderedCollection(qual)
          }
        case _ => ()
      }
      hasUnorderedBaseType(tree.tpe)
    }

    /** Extracts `(receiver, methodName)` from Select / TypeApply / Apply chains. */
    private def unwrapCall(tree: Tree): Option[(Tree, String)] = tree match {
      case Select(qual, name)                         => Some((qual, name.decoded))
      case TypeApply(Select(qual, name), _)           => Some((qual, name.decoded))
      case Apply(Select(qual, name), _)               => Some((qual, name.decoded))
      case Apply(TypeApply(Select(qual, name), _), _) => Some((qual, name.decoded))
      case Apply(inner: Apply, _)                     => unwrapCall(inner)
      case _                                          => None
    }

    /** Unwraps nested Apply/TypeApply to reach the head Select (if any) and collect argument lists.
      */
    private def decomposeApply(tree: Tree): Option[(Select, List[List[Tree]])] = {
      def loop(t: Tree, acc: List[List[Tree]]): Option[(Select, List[List[Tree]])] = t match {
        case Apply(fun, args)  => loop(fun, args :: acc)
        case TypeApply(fun, _) => loop(fun, acc)
        case sel: Select       => Some((sel, acc))
        case _                 => None
      }
      loop(tree, Nil)
    }

    private def isZeroArgConstructor(sym: Symbol): Boolean = {
      sym != null && sym.isConstructor && sym.paramLists.flatten.isEmpty
    }

    private def isDefaultCharsetPrintWriter(ctorSym: Symbol): Boolean = {
      if (ctorSym == null || !ctorSym.isConstructor) return false
      if (fullNameOf(ctorSym.owner) != "java.io.PrintWriter") return false
      val paramTypes = ctorSym.paramLists.flatten.map(_.info.dealias.typeSymbol.fullName)
      if (paramTypes.isEmpty) return false
      // Wrapping an existing java.io.Writer is already character-based.
      if (paramTypes.head == "java.io.Writer") return false
      // Explicit Charset overload is deterministic.
      if (paramTypes.contains("java.nio.charset.Charset")) return false
      // Two-arg (File, String) or (String, String) accepts an explicit charset name.
      if (
        paramTypes == List("java.io.File", "java.lang.String") ||
        paramTypes == List("java.lang.String", "java.lang.String")
      ) {
        return false
      }
      true
    }

    private def isDefaultCharsetFileReaderWriter(ctorSym: Symbol): Boolean = {
      if (ctorSym == null || !ctorSym.isConstructor) return false
      val owner = fullNameOf(ctorSym.owner)
      if (owner != "java.io.FileWriter" && owner != "java.io.FileReader") return false
      val paramTypes = ctorSym.paramLists.flatten.map(_.info.dealias.typeSymbol.fullName)
      !paramTypes.contains("java.nio.charset.Charset")
    }

    private def isZip1980SentinelCall(sel: Select, argLists: List[List[Tree]]): Boolean = {
      if (fullNameOf(sel.symbol) != "java.time.LocalDateTime.of") return false
      val intArgs = argLists.flatten.collect { case Literal(Constant(v: Int)) =>
        v
      }
      intArgs == List(1980, 1, 1, 0, 0, 0) || intArgs == List(1980, 1, 1, 0, 0)
    }

    private def markExempt(t: Tree): Unit = {
      exemptSubtrees.put(t, java.lang.Boolean.TRUE)
      t match {
        case Apply(fun, _)     => markExempt(fun)
        case TypeApply(fun, _) => markExempt(fun)
        case _                 => ()
      }
    }

    private def isExempt(t: Tree): Boolean = exemptSubtrees.containsKey(t)

    private def exprReturnsUnordered(tree: Tree): Boolean = tree match {
      case Block(_, expr)    => exprReturnsUnordered(expr)
      case Match(_, cases)   => cases.exists(cd => exprReturnsUnordered(cd.body))
      case If(_, t, e)       => exprReturnsUnordered(t) || exprReturnsUnordered(e)
      case Function(_, body) => exprReturnsUnordered(body)
      case other             => isUnorderedCollection(other)
    }

    private def lambdaReturnsUnordered(arg: Tree): Boolean = arg match {
      case Function(_, body)           => exprReturnsUnordered(body)
      case Block(_, Function(_, body)) => exprReturnsUnordered(body)
      case _                           => false
    }

    private def checkCall(tree: Tree, sel: Select, argLists: List[List[Tree]]): Unit = {
      if (isExempt(tree) || isExempt(sel)) return
      val methodName  = sel.name.decoded
      val sym         = sel.symbol
      val symFullName = fullNameOf(sym)
      val ownerName   = fullNameOf(if (sym != null) sym.owner else NoSymbol)
      val qual        = sel.qualifier
      val qualSymName = fullNameOf(if (qual.symbol != null) qual.symbol else NoSymbol)
      val qualTpeName =
        if (qual.tpe != null && qual.tpe != NoType) fullNameOf(qual.tpe.widen.typeSymbol) else ""

      // 1. Exempt `.toSeq`/`.toList`/`.to(...)` or ordered `flatMap` when immediately sorted or
      // converted to Set/Map.
      if (SortOrUnorderedSinkMethods.contains(methodName)) {
        unwrapCall(qual) match {
          case Some((innerQual, innerMethod))
              if (UnsortedSeqConversions.contains(innerMethod) || innerMethod == "to") &&
                isUnorderedCollection(innerQual) =>
            markExempt(qual)
          case Some((innerQual, "flatMap")) if !isUnorderedCollection(innerQual) =>
            markExempt(qual)
          case _ => ()
        }
      }

      // 2. Unordered Map/Set order-sensitive method call.
      if (isUnorderedCollection(qual)) {
        if (OrderSensitiveMethods.contains(methodName)) {
          report(
            tree.pos,
            "unordered-collection-op",
            s"Calling '.$methodName' on unordered collection (${qual.tpe.widen}) depends on " +
              "hash-table or JVM identity-hash order. Convert and sort via '.toSeq.sorted' or " +
              "'.toSeq.sortBy(...)' first, or use an ordered collection (SeqMap/LinkedHashMap)."
          )
        } else if (UnsortedSeqConversions.contains(methodName)) {
          report(
            tree.pos,
            "unordered-collection-conversion",
            s"Converting unordered collection (${qual.tpe.widen}) with '.$methodName' without " +
              "immediately sorting preserves hash-table order. Chain '.sorted' or '.sortBy(...)'."
          )
        } else if (
          methodName == "to" && !hasOrderedType(tree.tpe) && !hasUnorderedBaseType(tree.tpe)
        ) {
          report(
            tree.pos,
            "unordered-collection-conversion",
            s"Converting unordered collection (${qual.tpe.widen}) via '.to(...)' without sorting " +
              "preserves hash-table order. Sort with '.toSeq.sorted' or '.toSeq.sortBy(...)'."
          )
        }
      }

      // 3. `orderedSeq.flatMap(_.unorderedMap.values)` without immediate `.toSet`/`.sorted`.
      if (methodName == "flatMap" && !isUnorderedCollection(qual)) {
        if (argLists.headOption.exists(args => args.exists(lambdaReturnsUnordered))) {
          report(
            tree.pos,
            "unordered-flatmap-result",
            "Returning an unordered Map/Set view from 'flatMap' leaks hash-table iteration order " +
              "into the resulting sequence. Sort the inner collection or sink into '.toSet'/'.sorted'."
          )
        }
      }

      // 4. Unordered mutable collection factories (e.g. `mutable.Map()`, `mutable.HashSet.empty`).
      // Only match companion module calls so `val m: mutable.Map[K, V]; m(k)` lookups are not
      // confused with factory construction.
      val isModuleQual = qual.symbol != null && (qual.symbol.isModule || qual.symbol.isModuleClass)
      if (
        isModuleQual &&
        UnorderedMutableFactoryMethods.contains(methodName) &&
        (UnorderedMutableConstructors.contains(qualSymName) ||
          UnorderedMutableConstructors.contains(qualTpeName))
      ) {
        report(
          tree.pos,
          "unordered-mutable-collection",
          s"Avoid unordered mutable collection '$qualSymName.$methodName' in Chisel RTL. " +
            "Use mutable.LinkedHashMap, mutable.LinkedHashSet, or immutable SeqMap/TreeMap."
        )
      }

      // 5. Unordered `new` constructors (mutable.HashMap, java.util.HashMap, Date(), PrintWriter, etc.).
      if (sym != null && sym.isConstructor) {
        if (UnorderedMutableConstructors.contains(ownerName)) {
          report(
            tree.pos,
            "unordered-mutable-collection",
            s"Avoid unordered mutable collection 'new $ownerName' in Chisel RTL. " +
              "Use mutable.LinkedHashMap, mutable.LinkedHashSet, or immutable SeqMap/TreeMap."
          )
        } else if (RandomClassesOrModules.contains(ownerName)) {
          report(
            tree.pos,
            "nondeterministic-random",
            s"Avoid nondeterministic randomness ('new $ownerName') during Chisel elaboration."
          )
        } else if (ownerName == "java.util.Date" && isZeroArgConstructor(sym)) {
          report(
            tree.pos,
            "nondeterministic-time",
            "Avoid wall-clock 'new java.util.Date()' during Chisel elaboration."
          )
        } else if (isDefaultCharsetPrintWriter(sym) || isDefaultCharsetFileReaderWriter(sym)) {
          report(
            tree.pos,
            "default-charset-io",
            s"Specify StandardCharsets.UTF_8 explicitly in 'new $ownerName(...)' instead of " +
              "relying on the JVM default charset."
          )
        }
      }

      // 6. Nondeterministic randomness, time, env/filesystem, identityHashCode, and parallel collections.
      if (
        RandomMethods.contains(symFullName) || RandomClassesOrModules.contains(ownerName) ||
        RandomClassesOrModules.contains(qualSymName)
      ) {
        if (sym == null || !sym.isConstructor) {
          report(
            tree.pos,
            "nondeterministic-random",
            s"Avoid nondeterministic randomness ('$symFullName') during Chisel elaboration."
          )
        }
      } else if (NondeterministicTimeMethods.contains(symFullName)) {
        report(
          tree.pos,
          "nondeterministic-time",
          s"Avoid wall-clock or monotonic time ('$symFullName') during Chisel elaboration."
        )
      } else if (AmbientEnvOrFsMethods.contains(symFullName)) {
        report(
          tree.pos,
          "ambient-env-or-fs",
          s"Avoid reading ambient environment variables or unsorted directory listings ('$symFullName')."
        )
      } else if (symFullName == "java.lang.System.identityHashCode") {
        report(
          tree.pos,
          "identity-hash",
          "Avoid System.identityHashCode; it varies across JVMs and heap layouts."
        )
      } else if (
        symFullName.startsWith("scala.collection.parallel.") ||
        (tree.tpe != null && tree.tpe != NoType &&
          tree.tpe.widen.dealias.baseClasses.exists(
            _.fullName.startsWith("scala.collection.parallel.")
          ))
      ) {
        report(
          tree.pos,
          "parallel-collection",
          "Avoid parallel collections during Chisel elaboration."
        )
      } else if (symFullName == "java.lang.String.getBytes" && argLists.flatten.isEmpty) {
        report(
          tree.pos,
          "default-charset-io",
          "Specify StandardCharsets.UTF_8 in String.getBytes(StandardCharsets.UTF_8) instead of " +
            "relying on the JVM default charset."
        )
      } else if (isZip1980SentinelCall(sel, argLists)) {
        report(
          tree.pos,
          "zip-dostime-1980-sentinel",
          "Avoid 1980-01-01 00:00:00 in ZipEntry.setTimeLocal: OpenJDK treats it as " +
            "DOSTIME_BEFORE_1980 and emits a timezone-dependent 0x5455 extra field. " +
            "Use LocalDateTime.of(1980, 1, 2, 0, 0, 0) or later."
        )
      }
    }

    private def checkIdent(ident: Ident): Unit = {
      if (isExempt(ident)) return
      val symFullName = fullNameOf(ident.symbol)
      if (RandomMethods.contains(symFullName)) {
        report(
          ident.pos,
          "nondeterministic-random",
          s"Avoid nondeterministic randomness ('$symFullName') during Chisel elaboration."
        )
      } else if (NondeterministicTimeMethods.contains(symFullName)) {
        report(
          ident.pos,
          "nondeterministic-time",
          s"Avoid wall-clock or monotonic time ('$symFullName') during Chisel elaboration."
        )
      } else if (AmbientEnvOrFsMethods.contains(symFullName)) {
        report(
          ident.pos,
          "ambient-env-or-fs",
          s"Avoid reading ambient environment variables or unsorted directory listings ('$symFullName')."
        )
      } else if (symFullName == "java.lang.System.identityHashCode") {
        report(
          ident.pos,
          "identity-hash",
          "Avoid System.identityHashCode; it varies across JVMs and heap layouts."
        )
      }
    }

    override def traverse(tree: Tree): Unit = tree match {
      // Skip compiler-generated synthetic definitions (case class equals/hashCode/toString/copy).
      case d: MemberDef if d.symbol != null && (d.symbol.isSynthetic || d.symbol.isArtifact) =>
        ()

      case d: MemberDef =>
        withSuppression(hasSuppressAnnotation(d.symbol)) {
          super.traverse(d)
        }

      case Annotated(annot, arg) =>
        val suppressHere = annot.tpe != null &&
          annot.tpe.typeSymbol.fullName == "java.lang.SuppressWarnings" &&
          annot.exists {
            case Literal(Constant(s: String)) => s == SuppressKey || s == "all"
            case _                            => false
          }
        withSuppression(suppressHere) {
          traverse(arg)
        }

      case app: Apply =>
        decomposeApply(app) match {
          case Some((sel, argLists)) =>
            checkCall(app, sel, argLists)
            // Traverse qualifier and arguments without re-checking the inner Select/Apply nodes
            // of this exact call chain.
            traverse(sel.qualifier)
            argLists.foreach(_.foreach(traverse))
          case None =>
            super.traverse(app)
        }

      case ta: TypeApply =>
        decomposeApply(ta) match {
          case Some((sel, argLists)) =>
            checkCall(ta, sel, argLists)
            traverse(sel.qualifier)
          case None =>
            super.traverse(ta)
        }

      case sel: Select =>
        checkCall(sel, sel, Nil)
        traverse(sel.qualifier)

      case ident: Ident =>
        checkIdent(ident)

      case _ =>
        super.traverse(tree)
    }
  }
}
