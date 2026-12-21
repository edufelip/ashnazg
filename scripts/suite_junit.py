from xml.etree.ElementTree import Element, SubElement

def project(rows):
    cases = list(rows)
    suite = Element("testsuite", name="ashnazg", tests=str(len(cases)))
    for name, status in cases:
        case = SubElement(suite, "testcase", name=name)
        if status != "passed":
            SubElement(case, "failure" if status == "failed" else "error", type=status)
    suite.set("failures", str(len(suite.findall("testcase/failure"))))
    suite.set("errors", str(len(suite.findall("testcase/error"))))
    return suite
