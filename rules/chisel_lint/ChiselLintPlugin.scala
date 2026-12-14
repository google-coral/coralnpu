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

package coralnpu.lint

import scala.collection.mutable
import scala.tools.nsc.{Global, Phase}
import scala.tools.nsc.plugins.{Plugin, PluginComponent}

/** Scalac compiler plugin that enforces CoralNPU Chisel RTL lint rules on typed Scala ASTs.
  *
  * Rules:
  *   - `mux-up-to-1h-reg`: Passing a register as the default to `common.MuxUpTo1H`.
  *   - `concat-mux-reg`: Updating a register via `reg := Cat(... Mux(..., reg(...)) ...)`.
  *   - `predef-assert-in-rtl`: Calling `scala.Predef.assert(Boolean)` in Chisel RTL.
  *   - `uninit-vec`: Instantiating an uninitialized register vector `Reg(Vec(...))`.
  *   - `uninit-reg`: Instantiating bare `Reg(...)` or 1-arg `RegNext(x)` without reset init.
  *
  * Suppress an intentional exception with `@SuppressWarnings(Array("chisel-lint"))`,
  * `@SuppressWarnings(Array("chisel-lint:<rule>"))`, `// chisel-lint: allow`, or
  * `// chisel-lint: allow(<rule>)` on the same or preceding line.
  */
class ChiselLintPlugin(val global: Global) extends Plugin {
  val name: String        = "chisel-lint"
  val description: String =
    "Checks Chisel RTL sources against CoralNPU lint rules."

  private var warnOnly: Boolean          = false
  private var enabledOnly: Set[String]   = Set.empty
  private var disabledRules: Set[String] = Set.empty

  override def init(options: List[String], error: String => Unit): Boolean = {
    options.foreach {
      case "warn-only" =>
        warnOnly = true
      case s if s.startsWith("enable=") =>
        enabledOnly =
          enabledOnly ++ s.stripPrefix("enable=").split(",").map(_.trim).filter(_.nonEmpty)
      case s if s.startsWith("disable=") =>
        disabledRules =
          disabledRules ++ s.stripPrefix("disable=").split(",").map(_.trim).filter(_.nonEmpty)
      case other =>
        error(s"Unknown option for $name: $other")
    }
    true
  }

  override val optionsHelp: Option[String] = Some(
    """  -P:chisel-lint:warn-only            Report findings as warnings instead of errors.
      |  -P:chisel-lint:enable=<r1,r2,...>   Only run the listed rules.
      |  -P:chisel-lint:disable=<r1,r2,...>  Disable the listed rules.""".stripMargin
  )

  private def isRuleEnabled(rule: String): Boolean = {
    val allowedByEnable = enabledOnly.isEmpty || enabledOnly.contains(rule)
    allowedByEnable && !disabledRules.contains(rule)
  }

  val components: List[PluginComponent] = List(
    new ChiselLintComponent(global, () => warnOnly, isRuleEnabled)
  )
}

private class ChiselLintComponent(
  val global: Global,
  isWarnOnly: () => Boolean,
  isRuleEnabled: String => Boolean
) extends PluginComponent {
  import global._

  val phaseName: String                 = "chisel-lint"
  val runsAfter: List[String]           = List("typer")
  override val runsBefore: List[String] = List("patmat")

  private val AllowMarker = "chisel-lint: allow"
  private val SuppressKey = "chisel-lint"

  private val RegFactoryOwners: Set[String] = Set(
    "chisel3.Reg",
    "chisel3.RegInit",
    "chisel3.RegNext",
    "chisel3.RegEnable"
  )

  private val MuxOwners: Set[String] = Set(
    "chisel3.Mux",
    "chisel3.util.MuxCase",
    "chisel3.util.MuxLookup",
    "chisel3.util.Mux1H",
    "common.MuxUpTo1H"
  )

  private def isApplyLike(name: String): Boolean =
    name == "apply" || name == "do_apply" || name == "_applyImpl"

  def newPhase(prev: Phase): Phase = new StdPhase(prev) {
    def apply(unit: CompilationUnit): Unit = {
      val fileUsesChisel = unitContainsChisel(unit.body)
      val regSymbols     = mutable.Set[Symbol]()
      val localValRhs    = mutable.Map[Symbol, Tree]()

      // Pass 1: collect local register symbols and val aliases.
      collectUnitFacts(unit.body, regSymbols, localValRhs)

      // Pass 2: traverse and emit diagnostics.
      val traverser = new LintTraverser(
        fileUsesChisel,
        regSymbols.toSet,
        localValRhs.toMap
      )
      traverser.traverse(unit.body)
    }
  }

  private def unitContainsChisel(tree: Tree): Boolean = {
    var found = false
    val t     = new Traverser {
      override def traverse(node: Tree): Unit = {
        if (found) return
        node match {
          case Import(expr, _) if expr.tpe != null && expr.tpe.toString.contains("chisel3") =>
            found = true
          case d: ClassDef if d.symbol != null && isChiselType(d.symbol.tpe) =>
            found = true
          case _ =>
            super.traverse(node)
        }
      }
    }
    t.traverse(tree)
    found
  }

  private def fullNameOf(sym: Symbol): String = {
    if (sym == null || sym == NoSymbol) ""
    else sym.fullName.stripSuffix("$")
  }

  private def ownerFullNameOf(sym: Symbol): String = {
    if (sym == null || sym == NoSymbol || sym.owner == null || sym.owner == NoSymbol) ""
    else fullNameOf(sym.owner)
  }

  private def isChiselType(tpe: Type): Boolean = {
    if (tpe == null || tpe == NoType) false
    else
      tpe.dealias.baseClasses.exists { bc =>
        val fn = fullNameOf(bc)
        fn == "chisel3.Data" || fn == "chisel3.RawModule" || fn == "chisel3.Module"
      }
  }

  private def isVecType(tpe: Type): Boolean = {
    if (tpe == null || tpe == NoType) false
    else tpe.dealias.baseClasses.exists(bc => fullNameOf(bc) == "chisel3.Vec")
  }

  private def isImplicitArgTree(a: Tree): Boolean = {
    val tpe = a.tpe
    if (tpe == null) false
    else {
      val fn = fullNameOf(tpe.typeSymbol)
      fn.startsWith("chisel3.experimental.SourceInfo") ||
      fn == "chisel3.SourceInfo" ||
      fn == "chisel3.CompileOptions" ||
      fn.endsWith("SourceInfo")
    }
  }

  private def decomposeCall(tree: Tree): Option[(Symbol, Tree, List[List[Tree]])] = {
    def loop(t: Tree, acc: List[List[Tree]]): Option[(Symbol, Tree, List[List[Tree]])] = t match {
      case Apply(fun, args) =>
        val filtered = args.filterNot(isImplicitArgTree)
        val nextAcc  = if (filtered.isEmpty && args.nonEmpty) acc else filtered :: acc
        loop(fun, nextAcc)
      case TypeApply(fun, _) =>
        loop(fun, acc)
      case sel @ Select(qual, _) if sel.symbol != null && sel.symbol != NoSymbol =>
        Some((sel.symbol, qual, acc))
      case id @ Ident(_) if id.symbol != null && id.symbol != NoSymbol =>
        Some((id.symbol, EmptyTree, acc))
      case _ =>
        None
    }
    loop(tree, Nil)
  }

  private def unwrapChiselAutoName(tree: Tree): Tree = tree match {
    case Typed(expr, _) =>
      unwrapChiselAutoName(expr)
    case Function(Nil, body) =>
      unwrapChiselAutoName(body)
    case Block(_, expr) =>
      unwrapChiselAutoName(expr)
    case app: Apply =>
      decomposeCall(app) match {
        case Some((sym, _, argLists))
            if sym.name.toString.contains(
              "autoName"
            ) && argLists.nonEmpty && argLists.last.nonEmpty =>
          unwrapChiselAutoName(argLists.last.last)
        case _ =>
          tree
      }
    case _ =>
      tree
  }

  private def callTargetOwner(sym: Symbol, qual: Tree): String = {
    val qName =
      if (qual != EmptyTree && qual.tpe != null && qual.tpe.typeSymbol != NoSymbol)
        fullNameOf(qual.tpe.typeSymbol)
      else ""
    if (qName.nonEmpty) qName else ownerFullNameOf(sym)
  }

  private def isRegFactoryCall(tree: Tree): Boolean = {
    val unwrapped = unwrapChiselAutoName(tree)
    decomposeCall(unwrapped) match {
      case Some((sym, qual, _)) =>
        isApplyLike(sym.name.toString) &&
        (RegFactoryOwners.contains(callTargetOwner(sym, qual)) ||
          RegFactoryOwners.contains(ownerFullNameOf(sym)))
      case None =>
        false
    }
  }

  private def safeAccessed(sym: Symbol): Symbol =
    if (sym != null && sym != NoSymbol && sym.isAccessor) sym.accessed else NoSymbol

  private def safeGetter(sym: Symbol): Symbol =
    if (
      sym != null && sym != NoSymbol && sym.owner != null && sym.owner != NoSymbol && sym.isTerm && !sym.isMethod
    )
      sym.getterIn(sym.owner)
    else NoSymbol

  private def isUnassignedWireCall(tree: Tree): Boolean = {
    val unwrapped = unwrapChiselAutoName(tree)
    decomposeCall(unwrapped) match {
      case Some((sym, qual, _)) =>
        val owner = callTargetOwner(sym, qual)
        isApplyLike(sym.name.toString) && owner == "chisel3.Wire"
      case None =>
        false
    }
  }

  private def recordValSymbols[V](sym: Symbol, value: V, table: mutable.Map[Symbol, V]): Unit = {
    table(sym) = value
    val acc = safeAccessed(sym)
    if (acc != NoSymbol) table(acc) = value
    val getter = safeGetter(sym)
    if (getter != NoSymbol) table(getter) = value
  }

  private def collectUnitFacts(
    tree: Tree,
    regSymbols: mutable.Set[Symbol],
    localValRhs: mutable.Map[Symbol, Tree]
  ): Unit = {
    val t = new Traverser {
      override def traverse(node: Tree): Unit = node match {
        case vd: ValDef if vd.symbol != null && vd.symbol != NoSymbol =>
          val isReg = isRegFactoryCall(vd.rhs)
          if (isReg) {
            regSymbols += vd.symbol
            val acc = safeAccessed(vd.symbol)
            if (acc != NoSymbol) regSymbols += acc
            val getter = safeGetter(vd.symbol)
            if (getter != NoSymbol) regSymbols += getter
          } else if (
            !vd.rhs.isEmpty && isChiselType(vd.symbol.tpe) && !isUnassignedWireCall(vd.rhs)
          ) {
            recordValSymbols(vd.symbol, unwrapChiselAutoName(vd.rhs), localValRhs)
          }
          super.traverse(vd)

        case _ =>
          super.traverse(node)
      }
    }
    t.traverse(tree)
  }

  private def rootSymbolOf(tree: Tree): Option[Symbol] = {
    def loop(t: Tree): Option[Symbol] = t match {
      case id: Ident if id.symbol != null && id.symbol != NoSymbol =>
        Some(id.symbol)
      case Select(This(_), _) if t.symbol != null && t.symbol != NoSymbol =>
        Some(t.symbol)
      case Select(qual, _) =>
        loop(qual).orElse(Option(t.symbol).filter(_ != NoSymbol))
      case Apply(fun, _) =>
        loop(fun)
      case TypeApply(fun, _) =>
        loop(fun)
      case _ =>
        None
    }
    loop(unwrapChiselAutoName(tree))
  }

  private def exprPathKey(tree: Tree): Option[String] = {
    def loop(t: Tree): Option[String] = t match {
      case id: Ident if id.symbol != null && id.symbol != NoSymbol =>
        Some(id.symbol.name.toString)
      case Select(This(_), name) =>
        Some(name.toString)
      case Select(qual, name) =>
        loop(qual).map(p => s"$p.${name.toString}")
      case Apply(Select(qual, name), List(Literal(Constant(idx)))) if name.toString == "apply" =>
        loop(qual).map(p => s"$p($idx)")
      case _ =>
        None
    }
    loop(unwrapChiselAutoName(tree))
  }

  private def isKnownRegExpr(tree: Tree, regSymbols: Set[Symbol]): Boolean = {
    def checkSym(sym: Symbol): Boolean = {
      if (sym == null || sym == NoSymbol) false
      else {
        val acc    = safeAccessed(sym)
        val getter = safeGetter(sym)
        regSymbols.contains(sym) ||
        (acc != NoSymbol && regSymbols.contains(acc)) ||
        (getter != NoSymbol && regSymbols.contains(getter))
      }
    }
    rootSymbolOf(tree).exists(checkSym)
  }

  private def treeReferencesTarget(
    tree: Tree,
    targetSym: Option[Symbol],
    targetPath: Option[String]
  ): Boolean = {
    var found = false
    val t     = new Traverser {
      override def traverse(node: Tree): Unit = {
        if (found) return
        if (targetPath.isDefined && exprPathKey(node) == targetPath) {
          found = true
          return
        }
        node match {
          case id: Ident
              if targetSym.isDefined && id.symbol != null &&
                (id.symbol == targetSym.get || safeAccessed(id.symbol) == targetSym.get) =>
            found = true
          case sel: Select
              if targetSym.isDefined && sel.symbol != null &&
                (sel.symbol == targetSym.get || safeAccessed(sel.symbol) == targetSym.get) =>
            found = true
          case _ =>
            super.traverse(node)
        }
      }
    }
    t.traverse(tree)
    found
  }

  private def resolveLocalAlias(
    tree: Tree,
    localValRhs: Map[Symbol, Tree],
    visited: Set[Symbol] = Set.empty,
    depth: Int = 0
  ): Tree = {
    val u = unwrapChiselAutoName(tree)
    if (depth >= 5) return u
    val symOpt = u match {
      case id: Ident if id.symbol != null && id.symbol != NoSymbol =>
        Some(id.symbol)
      case sel @ Select(This(_), _) if sel.symbol != null && sel.symbol != NoSymbol =>
        Some(sel.symbol)
      case _ =>
        None
    }
    symOpt match {
      case Some(sym) if !visited.contains(sym) =>
        val lookup = localValRhs
          .get(sym)
          .orElse(Option(safeAccessed(sym)).filter(_ != NoSymbol).flatMap(localValRhs.get))
          .orElse(Option(safeGetter(sym)).filter(_ != NoSymbol).flatMap(localValRhs.get))
        lookup match {
          case Some(rhs) => resolveLocalAlias(rhs, localValRhs, visited + sym, depth + 1)
          case None      => u
        }
      case _ =>
        u
    }
  }

  private def collectOuterMuxLeaves(
    tree: Tree,
    localValRhs: Map[Symbol, Tree],
    depth: Int = 0
  ): List[(Position, Tree)] = {
    val sitePos  = tree.pos
    val resolved = resolveLocalAlias(tree, localValRhs)
    if (depth >= 8) return List((sitePos, resolved))
    decomposeCall(resolved) match {
      case Some((sym, qual, argLists)) if isApplyLike(sym.name.toString) =>
        val owner    = callTargetOwner(sym, qual)
        val symOwner = ownerFullNameOf(sym)
        if (owner == "chisel3.Mux" || symOwner == "chisel3.Mux") {
          val arms = argLists.headOption.map(_.drop(1)).getOrElse(Nil)
          if (arms.nonEmpty) arms.flatMap(collectOuterMuxLeaves(_, localValRhs, depth + 1))
          else List((sitePos, resolved))
        } else if (owner == "chisel3.util.MuxCase" || symOwner == "chisel3.util.MuxCase") {
          val defaultLeaf = argLists.headOption.flatMap(_.headOption).toList
          val seqTrees    = argLists.headOption.map(_.drop(1)).getOrElse(Nil)
          val mappingVals = seqTrees.flatMap(extractMappingValues)
          (defaultLeaf ++ mappingVals).flatMap(collectOuterMuxLeaves(_, localValRhs, depth + 1))
        } else {
          List((sitePos, resolved))
        }
      case _ =>
        List((sitePos, resolved))
    }
  }

  private def extractMappingValues(tree: Tree): List[Tree] = {
    val u = unwrapChiselAutoName(tree)
    decomposeCall(u) match {
      case Some((sym, _, args))
          if sym.name.toString == "$minus$greater" || ownerFullNameOf(sym) == "scala.Tuple2" =>
        args.flatten.lastOption.toList
      case Some((sym, qual, args))
          if ownerFullNameOf(sym).startsWith("scala.collection") ||
            callTargetOwner(sym, qual).endsWith("Seq") =>
        args.flatten.flatMap(extractMappingValues)
      case _ =>
        Nil
    }
  }

  private def treeContainsMuxReferencing(
    tree: Tree,
    targetSym: Option[Symbol],
    targetPath: Option[String],
    localValRhs: Map[Symbol, Tree],
    aliasDepth: Int = 0
  ): Boolean = {
    val resolved = resolveLocalAlias(tree, localValRhs)
    var found    = false
    val t        = new Traverser {
      override def traverse(node: Tree): Unit = {
        if (found) return
        node match {
          case app: Apply =>
            decomposeCall(app) match {
              case Some((sym, qual, argLists))
                  if MuxOwners.contains(callTargetOwner(sym, qual)) ||
                    MuxOwners.contains(ownerFullNameOf(sym)) =>
                if (
                  argLists.flatten.exists(arg =>
                    treeReferencesTarget(resolveLocalAlias(arg, localValRhs), targetSym, targetPath)
                  )
                ) {
                  found = true
                  return
                }
              case _ => ()
            }
            super.traverse(app)
          case id: Ident if aliasDepth < 4 && localValRhs.contains(id.symbol) =>
            if (
              treeContainsMuxReferencing(
                localValRhs(id.symbol),
                targetSym,
                targetPath,
                localValRhs,
                aliasDepth + 1
              )
            ) {
              found = true
            }
          case sel @ Select(This(_), _) if aliasDepth < 4 && sel.symbol != null =>
            val alias = localValRhs
              .get(sel.symbol)
              .orElse(
                Option(safeAccessed(sel.symbol)).filter(_ != NoSymbol).flatMap(localValRhs.get)
              )
            alias.foreach { rhs =>
              if (
                treeContainsMuxReferencing(rhs, targetSym, targetPath, localValRhs, aliasDepth + 1)
              ) {
                found = true
              }
            }
          case _ =>
            super.traverse(node)
        }
      }
    }
    t.traverse(resolved)
    found
  }

  private class LintTraverser(
    fileUsesChisel: Boolean,
    regSymbols: Set[Symbol],
    localValRhs: Map[Symbol, Tree]
  ) extends Traverser {
    private val suppressedRules = mutable.Stack[Set[String]]()
    private var whenDepth: Int  = 0

    private def isSuppressedByAnnotation(rule: String): Boolean =
      suppressedRules.exists(set => set.contains("*") || set.contains(rule))

    private def parseSuppressString(s: String): Option[String] = {
      if (s == SuppressKey || s == "all") Some("*")
      else if (s.startsWith(s"$SuppressKey:")) Some(s.stripPrefix(s"$SuppressKey:"))
      else None
    }

    private def extractFromClassfileArg(arg: ClassfileAnnotArg): Set[String] = arg match {
      case LiteralAnnotArg(Constant(s: String)) => parseSuppressString(s).toSet
      case ArrayAnnotArg(args)                  => args.flatMap(extractFromClassfileArg).toSet
      case NestedAnnotArg(annInfo)              => extractFromAnnotInfo(annInfo)
      case _                                    => Set.empty
    }

    private def extractFromAnnotInfo(annot: AnnotationInfo): Set[String] = {
      if (annot.tree.tpe == null) return Set.empty
      if (annot.tree.tpe.typeSymbol.fullName != "java.lang.SuppressWarnings") return Set.empty
      val fromTree = annot.args.flatMap { arg =>
        val hits = mutable.Set[String]()
        val t    = new Traverser {
          override def traverse(n: Tree): Unit = n match {
            case Literal(Constant(s: String)) =>
              parseSuppressString(s).foreach(hits += _)
            case _ =>
              super.traverse(n)
          }
        }
        t.traverse(arg)
        hits
      }.toSet
      val fromAssocs = annot.assocs.flatMap { case (_, arg) => extractFromClassfileArg(arg) }.toSet
      fromTree ++ fromAssocs
    }

    private def extractSuppressedRules(sym: Symbol): Set[String] = {
      if (sym == null || sym == NoSymbol) return Set.empty
      val syms = List(sym, safeAccessed(sym), safeGetter(sym)).filter(_ != NoSymbol)
      syms.flatMap(_.annotations.flatMap(extractFromAnnotInfo)).toSet
    }

    private def hasAllowComment(pos: Position, rule: String): Boolean = {
      if (pos == null || !pos.isDefined || pos.source == null) return false
      val src                               = pos.source
      val line                              = pos.line
      def lineAllows(lineNum: Int): Boolean = {
        if (lineNum < 1) return false
        val startOffset = src.lineToOffset(lineNum - 1)
        if (startOffset < 0 || startOffset >= src.length) return false
        val content = src.lineToString(lineNum - 1)
        val idx     = content.indexOf(AllowMarker)
        if (idx < 0) return false
        val after = content.substring(idx + AllowMarker.length).trim
        if (after.startsWith("(")) {
          val close = after.indexOf(')')
          if (close > 0) {
            val rules = after.substring(1, close).split(",").map(_.trim)
            rules.contains(rule)
          } else {
            false
          }
        } else {
          true
        }
      }
      lineAllows(line) || lineAllows(line - 1)
    }

    private def report(pos: Position, rule: String, message: String): Unit = {
      if (!isRuleEnabled(rule)) return
      if (isSuppressedByAnnotation(rule) || hasAllowComment(pos, rule)) return
      val fullMsg = s"[$SuppressKey] [$rule] $message"
      if (isWarnOnly()) {
        reporter.warning(pos, fullMsg)
      } else {
        reporter.error(pos, fullMsg)
      }
    }

    private def withSuppression(rules: Set[String])(body: => Unit): Unit = {
      if (rules.nonEmpty) suppressedRules.push(rules)
      try body
      finally if (rules.nonEmpty) suppressedRules.pop()
    }

    private def checkConnect(pos: Position, lhs: Tree, rhs: Tree): Unit = {
      val lhsIsReg  = isKnownRegExpr(lhs, regSymbols)
      val lhsSym    = rootSymbolOf(lhs)
      val lhsPath   = exprPathKey(lhs)
      val unwrapped = resolveLocalAlias(rhs, localValRhs)

      decomposeCall(unwrapped) match {
        case Some((sym, qual, argLists)) =>
          val owner = callTargetOwner(sym, qual)
          val name  = sym.name.toString

          // 1. reg := MuxUpTo1H(reg, ...)
          if (
            owner == "common.MuxUpTo1H" && isApplyLike(name) &&
            argLists.nonEmpty && argLists.head.nonEmpty
          ) {
            val defaultVal = argLists.head.head
            val sameTarget =
              (lhsPath.isDefined && exprPathKey(defaultVal) == lhsPath) ||
                (lhsSym.isDefined && rootSymbolOf(defaultVal) == lhsSym && exprPathKey(
                  lhs
                ) == exprPathKey(defaultVal))
            if (sameTarget && !isKnownRegExpr(defaultVal, regSymbols)) {
              report(
                unwrapped.pos,
                "mux-up-to-1h-reg",
                s"Passing '${lhsPath.getOrElse("register")}' as default to 'common.MuxUpTo1H' buries self-feedback in an OR-reduction tree and breaks clock gating; hoist the hold outside with 'Mux(sels.reduce(_ || _), Mux1H(sels, vals), reg)'."
              )
            }
          }
        case None => ()
      }

      if (whenDepth == 0 && lhsIsReg) {
        val leaves       = collectOuterMuxLeaves(rhs, localValRhs)
        val hasOuterHold =
          leaves.exists { case (_, leaf) => lhsPath.isDefined && exprPathKey(leaf) == lhsPath }
        if (!hasOuterHold) {
          var reportedConcat = false
          for ((leafPos, leaf) <- leaves) {
            val diagPos = if (leafPos != null && leafPos.isDefined) leafPos else pos
            decomposeCall(leaf) match {
              case Some((sym, qual, argLists)) =>
                val owner = callTargetOwner(sym, qual)
                val name  = sym.name.toString

                // reg := Cat(... Mux(..., reg(...)) ...) (direct, via local val aliases, or in a no-hold Mux)
                if (!reportedConcat && owner == "chisel3.util.Cat" && isApplyLike(name)) {
                  if (
                    argLists.flatten.exists(
                      treeContainsMuxReferencing(_, lhsSym, lhsPath, localValRhs)
                    )
                  ) {
                    reportedConcat = true
                    report(
                      diagPos,
                      "concat-mux-reg",
                      s"Bit-sliced 'Cat(Mux(...))' update on register '${lhsPath.getOrElse("reg")}' wraps self-feedback without an outer hold and blocks clock gating; hoist 'Mux' outside 'Cat' or split sub-fields into a 'Bundle' or 'Vec'."
                    )
                  }
                }
              case None => ()
            }
          }
        }
      }
    }

    private def checkCall(app: Tree, sym: Symbol, qual: Tree, argLists: List[List[Tree]]): Unit = {
      val owner    = callTargetOwner(sym, qual)
      val symOwner = ownerFullNameOf(sym)
      val name     = sym.name.toString

      // Connect: lhs := rhs (expands to `connect`, `$colon$eq`, or `do_$colon$eq`)
      if (
        (name == "connect" || name == "$colon$eq" || name == "do_$colon$eq") &&
        isChiselType(qual.tpe) && argLists.nonEmpty && argLists.head.nonEmpty
      ) {
        checkConnect(app.pos, qual, argLists.head.head)
        return
      }

      // 1. Predef.assert(Boolean) or chisel3.assert(Boolean) in Chisel RTL
      val isPredefAssert =
        (owner == "scala.Predef" || symOwner == "scala.Predef") && name == "assert"
      val isChiselBoolAssert =
        (owner == "chisel3.assert" || symOwner == "chisel3.assert") && isApplyLike(name) &&
          argLists.headOption
            .flatMap(_.headOption)
            .exists(a => a.tpe != null && a.tpe.widen =:= definitions.BooleanTpe)
      if (fileUsesChisel && (isPredefAssert || isChiselBoolAssert)) {
        report(
          app.pos,
          "predef-assert-in-rtl",
          "Avoid Scala 'Boolean' assert in Chisel RTL; use 'require(...)' for elaboration preconditions or pass a Chisel 'Bool' to hardware 'assert(...)'."
        )
      }

      // 2. Uninitialized Reg(...) and Reg(Vec(...))
      if (
        (owner == "chisel3.Reg" || symOwner == "chisel3.Reg") &&
        isApplyLike(name) && argLists.nonEmpty && argLists.head.nonEmpty
      ) {
        val arg = argLists.head.head
        if (isVecType(arg.tpe)) {
          report(
            app.pos,
            "uninit-vec",
            "Avoid uninitialized register vector 'Reg(Vec(...))'; initialize with 'RegInit(VecInit.fill(...)(...))'."
          )
        } else {
          report(
            app.pos,
            "uninit-reg",
            "Avoid uninitialized 'Reg(...)'; initialize with 'RegInit(...)' to prevent X-propagation."
          )
        }
      }

      // 3. 1-arg RegNext(x) without reset init
      if ((owner == "chisel3.RegNext" || symOwner == "chisel3.RegNext") && isApplyLike(name)) {
        val explicitArgs = argLists.headOption.getOrElse(Nil)
        if (explicitArgs.length == 1) {
          report(
            app.pos,
            "uninit-reg",
            "Avoid uninitialized 1-arg 'RegNext(next)'; pass an explicit reset value 'RegNext(next, init)'."
          )
        }
      }

      // MuxUpTo1H(reg, ...)
      if (
        (owner == "common.MuxUpTo1H" || symOwner == "common.MuxUpTo1H") &&
        isApplyLike(name) && argLists.nonEmpty && argLists.head.nonEmpty
      ) {
        val defaultVal = argLists.head.head
        if (isKnownRegExpr(defaultVal, regSymbols)) {
          val label = exprPathKey(defaultVal).getOrElse("register")
          report(
            app.pos,
            "mux-up-to-1h-reg",
            s"Passing register '$label' as default to 'common.MuxUpTo1H' buries self-feedback in an OR-reduction tree and breaks clock gating; hoist the hold outside with 'Mux(sels.reduce(_ || _), Mux1H(sels, vals), reg)'."
          )
        }
      }
    }

    private def isConditionalBlockCall(sym: Symbol, qual: Tree): Boolean = {
      val owner    = callTargetOwner(sym, qual)
      val symOwner = ownerFullNameOf(sym)
      val name     = sym.name.toString
      val isWhen   =
        (owner == "chisel3.when" || symOwner == "chisel3.when") && isApplyLike(name)
      val isWhenCtx =
        (owner == "chisel3.WhenContext" || symOwner == "chisel3.WhenContext") &&
          (name == "elsewhen" || name == "do_elsewhen" || name == "otherwise" || name == "do_otherwise")
      val isSwitchCase =
        (owner == "chisel3.util.is" || symOwner == "chisel3.util.is") && isApplyLike(name)
      isWhen || isWhenCtx || isSwitchCase
    }

    override def traverse(tree: Tree): Unit = tree match {
      case d: MemberDef if d.symbol != null && (d.symbol.isSynthetic || d.symbol.isArtifact) =>
        ()

      case d: MemberDef =>
        withSuppression(extractSuppressedRules(d.symbol)) {
          super.traverse(d)
        }

      case app: Apply =>
        decomposeCall(app) match {
          case Some((sym, qual, argLists)) =>
            checkCall(app, sym, qual, argLists)
            if (qual != EmptyTree) traverse(qual)
            if (isConditionalBlockCall(sym, qual) && argLists.nonEmpty) {
              argLists.init.foreach(_.foreach(traverse))
              whenDepth += 1
              try argLists.last.foreach(traverse)
              finally whenDepth -= 1
            } else {
              argLists.foreach(_.foreach(traverse))
            }
          case None =>
            super.traverse(app)
        }

      case _ =>
        super.traverse(tree)
    }
  }
}
