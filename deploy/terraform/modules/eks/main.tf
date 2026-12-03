data "aws_partition" "current" {}

locals {
  # Settings shared by both managed node groups.
  node_group_defaults = {
    # AL2 AMIs are not published for Kubernetes 1.33+; AL2023 is the supported default.
    ami_type = "AL2023_x86_64_STANDARD"

    # IMDSv2 only, hop limit 1: pods cannot reach the node role through IMDS and must use
    # IRSA/Pod Identity. Add-ons that read IMDS (e.g. the AWS Load Balancer Controller) get
    # region and VPC ID from their own configuration instead.
    metadata_options = {
      http_endpoint               = "enabled"
      http_tokens                 = "required"
      http_put_response_hop_limit = 1
    }

    # Node access through SSM Session Manager (no SSH keys, no port 22): used for on-node
    # packet captures (scripts/diameter-capture.sh) during Diameter incidents.
    iam_role_additional_policies = {
      ssm = "arn:${data.aws_partition.current.partition}:iam::aws:policy/AmazonSSMManagedInstanceCore"
    }

    update_config = {
      max_unavailable = 1
    }
  }

  charging_taints = {
    for k, v in {
      charging = {
        key    = "workload"
        value  = "charging"
        effect = "NO_SCHEDULE"
      }
    } : k => v if var.charging_node_group.taint
  }

  access_entries = {
    for arn in var.admin_role_arns : arn => {
      principal_arn = arn
      policy_associations = {
        cluster_admin = {
          policy_arn = "arn:${data.aws_partition.current.partition}:eks::aws:cluster-access-policy/AmazonEKSClusterAdminPolicy"
          access_scope = {
            type = "cluster"
          }
        }
      }
    }
  }
}

# Accepted risk (deploy/terraform/README.md, "Riscos aceitos"): the module's recommended node
# rules include egress_all. Nodes pull images and call AWS APIs through the NAT gateway (S3
# through its gateway endpoint); an egress allow-list needs interface endpoints for ECR, STS,
# EC2, logs and SSM first. Re-evaluated when the ignore expires.
#trivy:ignore:AWS-0104:exp:2027-06-30
module "eks" {
  source  = "terraform-aws-modules/eks/aws"
  version = "~> 21.30"

  cluster_name    = var.cluster_name
  cluster_version = var.cluster_version

  # Private endpoint always on; the public one, when enabled, is allow-listed.
  cluster_endpoint_private_access      = true
  cluster_endpoint_public_access       = var.endpoint_public_access
  cluster_endpoint_public_access_cidrs = var.endpoint_public_access ? var.endpoint_public_access_cidrs : null

  # Access entries only (no aws-auth ConfigMap).
  authentication_mode                      = "API"
  enable_cluster_creator_admin_permissions = var.enable_cluster_creator_admin_permissions
  access_entries                           = local.access_entries

  # Envelope encryption of Kubernetes Secrets (Oracle credentials) with a dedicated CMK.
  create_kms_key                  = true
  enable_kms_key_rotation         = true
  kms_key_deletion_window_in_days = 30
  cluster_encryption_config = {
    resources = ["secrets"]
  }

  cluster_enabled_log_types              = ["api", "audit", "authenticator"]
  cloudwatch_log_group_retention_in_days = var.control_plane_log_retention_days

  vpc_id                   = var.vpc_id
  subnet_ids               = var.private_subnet_ids
  control_plane_subnet_ids = var.intra_subnet_ids

  cluster_addons = {
    coredns = {
      most_recent = true
    }
    kube-proxy = {
      most_recent = true
    }
    vpc-cni = {
      most_recent = true
      # Applied before the node groups exist, so the first nodes already enforce policies.
      before_compute = true
      # Native NetworkPolicy enforcement (eBPF network policy agent): required by the ocs
      # chart, which isolates OCS port 3868 to the DRA pods.
      configuration_values = jsonencode({
        enableNetworkPolicy = "true"
      })
    }
    aws-ebs-csi-driver = {
      most_recent              = true
      service_account_role_arn = module.ebs_csi_irsa.iam_role_arn
      # Creates the default StorageClass (ebs-csi-default-sc, WaitForFirstConsumer) used by
      # the OCS volumeClaimTemplates: the zonal EBS volume follows the pod's scheduled zone.
      configuration_values = jsonencode({
        defaultStorageClass = {
          enabled = true
        }
      })
    }
    eks-pod-identity-agent = {
      most_recent    = true
      before_compute = true
    }
  }

  eks_managed_node_groups = {
    system = merge(local.node_group_defaults, {
      name           = "system"
      instance_types = var.system_node_group.instance_types
      capacity_type  = "ON_DEMAND"
      min_size       = var.system_node_group.min_size
      max_size       = var.system_node_group.max_size
      # Read only at creation: the module ignores later drift so autoscaling is not undone.
      desired_size = var.system_node_group.desired_size

      block_device_mappings = {
        xvda = {
          device_name = "/dev/xvda"
          ebs = {
            volume_size           = var.system_node_group.disk_size_gib
            volume_type           = "gp3"
            encrypted             = true
            delete_on_termination = true
          }
        }
      }

      labels = {
        workload = "system"
      }
    })

    charging = merge(local.node_group_defaults, {
      name           = "charging"
      instance_types = var.charging_node_group.instance_types
      capacity_type  = var.charging_node_group.capacity_type
      min_size       = var.charging_node_group.min_size
      max_size       = var.charging_node_group.max_size
      desired_size   = var.charging_node_group.desired_size

      block_device_mappings = {
        xvda = {
          device_name = "/dev/xvda"
          ebs = {
            volume_size           = var.charging_node_group.disk_size_gib
            volume_type           = "gp3"
            encrypted             = true
            delete_on_termination = true
          }
        }
      }

      # Target of ocs.nodeSelector / dra.nodeSelector in the Helm chart.
      labels = {
        workload = "charging"
      }
      taints = local.charging_taints
    })
  }

  node_security_group_additional_rules = {
    # With ip targets and client IP preservation the NLB delivers PGW/SMF packets to the
    # DRA pod IP with the original source address, so the node security group (shared by
    # the pods under the VPC CNI) must admit the core-network CIDRs themselves.
    ingress_diameter_clients = {
      description = "Diameter Gy/Ro from core-network PGW/SMF to DRA pods via internal NLB"
      type        = "ingress"
      protocol    = "tcp"
      from_port   = 3868
      to_port     = 3868
      cidr_blocks = var.diameter_client_cidrs
    }
    # NLB target health checks (HTTP /readyz) originate from the NLB ENIs in the VPC.
    ingress_nlb_health_checks = {
      description = "NLB health checks to the DRA admin port"
      type        = "ingress"
      protocol    = "tcp"
      from_port   = 9300
      to_port     = 9300
      cidr_blocks = [var.vpc_cidr_block]
    }
  }

  tags = var.tags
}

module "ebs_csi_irsa" {
  source  = "terraform-aws-modules/iam/aws//modules/iam-role-for-service-accounts-eks"
  version = "~> 6.11"

  role_name_prefix      = "${var.cluster_name}-ebs-csi-"
  attach_ebs_csi_policy = true

  oidc_providers = {
    this = {
      provider_arn               = module.eks.oidc_provider_arn
      namespace_service_accounts = ["kube-system:ebs-csi-controller-sa"]
    }
  }

  tags = var.tags
}
