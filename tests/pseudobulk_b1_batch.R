# Offline calibration entry point. Retain failures and never replace a failed fit.
source("/drivers/scrna_dreamlet.R")
for (root in list.dirs("/work", recursive=FALSE)) {
    tryCatch(run_b1(root,"/drivers",primary_only=TRUE),error=function(e) {
        writeLines(conditionMessage(e),file.path(root,"failure.txt"))
    })
}
