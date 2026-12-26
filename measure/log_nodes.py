"""Make a throwaway agent log what every node looks like: class, virtual or not, bounds in parent, Compose keys, verdict."""
import sys
path = sys.argv[1]; text = open(path).read()
old = "        if (!snap.provided) snap.provided = ProvidedNode.matches(node);\n"
assert text.count(old) == 1
open(path, "w").write(text.replace(old, old + """        try {
            long source = (Long) AccessibilityNodeInfo.class.getMethod("getSourceNodeId").invoke(node);
            Rect inParent = new Rect(); node.getBoundsInParent(inParent);
            android.util.Log.i("SILENT", node.getClassName() + "|virtual=" + ProvidedNode.isVirtual(source) + "|inParentEmpty=" + inParent.isEmpty()
                    + "|composeKeys=" + node.getAvailableExtraData().toString().contains("androidx.compose") + "|leaf=" + (node.getChildCount() == 0) + "|provided=" + ProvidedNode.matches(node));
        } catch (ReflectiveOperationException error) { android.util.Log.i("SILENT", "|" + error); }
"""))
