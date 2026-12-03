#!/usr/bin/env nextflow
// Tiny demo pipeline used by nf-cockpit's tests and demo mode.
params.input = null
params.outdir = 'results'

process FASTQC {
    tag "$sample"
    input: tuple val(sample), path(reads)
    output: path "*.html"
    script: "echo fastqc $sample > ${sample}_fastqc.html"
}

workflow {
    Channel.fromPath(params.input).splitCsv(header: true)
        .map { row -> tuple(row.sample, file(row.fastq_1)) } | FASTQC
}
