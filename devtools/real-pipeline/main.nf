#!/usr/bin/env nextflow
// A small real pipeline for nf-sluice's integration tests (tests/test_real_nextflow.py).
// No containers or downloads: every step is plain shell, so it runs anywhere Nextflow does.

params.input   = null
params.outdir  = 'results'
params.fail_at = ''        // set to ALIGN to make one task fail (exercises failure handling and resume)

process COUNT {
    tag "$sample"
    cpus 1
    memory '256 MB'

    input:
    tuple val(sample), path(reads)

    output:
    tuple val(sample), path("${sample}.count")

    script:
    """
    wc -c < ${reads} > ${sample}.count
    """
}

process ALIGN {
    tag "$sample"
    cpus 1
    memory '512 MB'

    input:
    tuple val(sample), path(counts)

    output:
    path "${sample}.bam.txt"

    script:
    def fail = params.fail_at == 'ALIGN' && sample.endsWith('_2')
    """
    sleep 1
    ${fail ? 'echo "not enough memory for BAM sorting" >&2; exit 137' : ''}
    cat ${counts} > ${sample}.bam.txt
    """
}

process REPORT {
    publishDir params.outdir, mode: 'copy'

    input:
    path bams

    output:
    path 'summary.txt'

    script:
    """
    cat ${bams} > summary.txt
    """
}

workflow {
    samples = channel.fromPath(params.input)
        .splitCsv(header: true)
        .map { row -> tuple(row.sample, file(row.fastq_1)) }
    COUNT(samples) | ALIGN | collect | REPORT
}
